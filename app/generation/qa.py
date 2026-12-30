# LlamaIndex Query Workflow.
from llama_index.core.workflow import Workflow, StartEvent, StopEvent, step, Context, Event
from llama_index.core.llms import ChatMessage
from typing import Union
import asyncio
import logging

from app.generation.llm import make_generation_llm
from app.generation.records import frame_records
from app.query.extractor import ExtractionBlocked, extract_query_params
from app.query.router import route
from app.query.retrieval import hebrew_date, retrieve
from app.storage.models import QueryParams, RetrievalResult
from app.deidentification.reid_map import reidentify_text, load as load_reid_map
from app.prompts.qa import (
    SUMMARIZE_PROMPT, FIND_SPECIFIC_PROMPT, CHECK_DOMAIN_PROMPT,
    COMPARE_PROGRESS_PROMPT, PROGRESS_TREND_PROMPT, FAMILY_A_PROMPT,
    GOALS_PROGRESS_PROMPT, COMPARE_DOCUMENTS_PROMPT, QA_SYSTEM_BASE,
    NO_RESULTS_MESSAGE, ERROR_MESSAGE, CANT_UNDERSTAND_MESSAGE,
    REID_MAP_MISSING_WARNING, ANSWER_TRUNCATED_WARNING,
    QA_SYSTEM_RECORDS, ANSWER_MARKER, QA_USER_LEAD_IN, QA_USER_REMINDER, BLOCKED_REPLY_MESSAGE,
)
from app.billing import credit_message, is_out_of_credit
from app.config import AppConfig
from app.netfree import is_netfree_block, netfree_message

logger = logging.getLogger(__name__)


class QueryStartEvent(StartEvent):
    question: str
    patient_id: str


class QueryParamsEvent(Event):
    params: QueryParams


class RouteDecisionEvent(Event):
    decision: object  # RouteDecision


class RetrievalResultEvent(Event):
    result: RetrievalResult
    params: QueryParams


class EmptyResultEvent(Event):
    message: str


class TokenizedAnswerEvent(Event):
    answer: str


class QueryWorkflow(Workflow):
    def __init__(self, config: AppConfig, db_path: str, pinecone_index, reid_map_path: str, **kwargs):
        super().__init__(**kwargs)
        self._config = config
        self._db_path = db_path
        self._pinecone_index = pinecone_index
        self._reid_map_path = reid_map_path
        self._llm = make_generation_llm(config)

    @step
    async def extract_step(self, ctx: Context, ev: QueryStartEvent) -> Union[QueryParamsEvent, StopEvent]:
        # Sync API calls run in a worker thread so they don't block the server's event loop (T6, item 32).
        try:
            params = await asyncio.to_thread(extract_query_params, ev.question, ev.patient_id, self._config)
        except ExtractionBlocked as e:
            return StopEvent(result=BLOCKED_REPLY_MESSAGE.format(raw=e.raw))
        if params is None:
            return StopEvent(result=CANT_UNDERSTAND_MESSAGE)
        await ctx.store.set("question", ev.question)
        return QueryParamsEvent(params=params)

    @step
    async def route_step(self, ctx: Context, ev: QueryParamsEvent) -> RouteDecisionEvent:
        decision = route(ev.params)
        return RouteDecisionEvent(decision=decision)

    @step
    async def retrieve_step(self, ctx: Context, ev: RouteDecisionEvent) -> Union[RetrievalResultEvent, EmptyResultEvent]:
        result = await asyncio.to_thread(retrieve, ev.decision, self._config, self._db_path, self._pinecone_index)
        if isinstance(result, str):
            return EmptyResultEvent(message=result)
        if result.count == 0:
            return EmptyResultEvent(message=NO_RESULTS_MESSAGE)
        return RetrievalResultEvent(result=result, params=ev.decision.params)

    @step
    async def empty_step(self, ctx: Context, ev: EmptyResultEvent) -> StopEvent:
        return StopEvent(result=ev.message)

    @step
    async def generate_step(self, ctx: Context, ev: RetrievalResultEvent) -> TokenizedAnswerEvent:
        question = await ctx.store.get("question", default="")
        result = ev.result
        params = ev.params

        try:
            chunks = result.chunks
            # These two are about one or two whole documents, each with a single date.
            framed = result.source_table not in ('document_sections', 'compare_documents')
            if framed and isinstance(chunks, dict):
                date_ref = hebrew_date(params.date_from or '')
                chunks = {
                    'before': frame_records(chunks.get('before', []), f"לפני {date_ref}"),
                    'after': frame_records(chunks.get('after', []), f"אחרי {date_ref}"),
                }
            elif framed:
                chunks = frame_records(chunks)

            if result.source_table == 'treatment_sessions' and isinstance(chunks, dict):
                before_text = '\n---\n'.join(chunks['before'])
                after_text = '\n---\n'.join(chunks['after'])
                prompt = COMPARE_PROGRESS_PROMPT.format(
                    date_ref=hebrew_date(params.date_from or ''),
                    context_before=before_text,
                    context_after=after_text,
                    question=question,
                )
            elif params.intent == 'goals_progress':
                context = '\n---\n'.join(chunks)
                prompt = GOALS_PROGRESS_PROMPT.format(context=context, question=question)
            elif params.intent == 'compare_documents':
                context = '\n---\n'.join(chunks)
                prompt = COMPARE_DOCUMENTS_PROMPT.format(context=context, question=question)
            elif params.intent == 'compare_progress':
                # Dateless progress question — chunks is a chronological list
                context = '\n---\n'.join(chunks)
                prompt = PROGRESS_TREND_PROMPT.format(context=context, question=question)
            elif params.intent == 'check_domain':
                context = '\n---\n'.join(chunks)
                prompt = CHECK_DOMAIN_PROMPT.format(domain=params.topic or '', context=context, question=question)
            elif result.source_table == 'document_sections':
                context = '\n---\n'.join(chunks)
                prompt = FAMILY_A_PROMPT.format(context=context, question=question)
            else:
                context = '\n---\n'.join(chunks if isinstance(chunks, list) else [])
                prompt = (
                    SUMMARIZE_PROMPT.format(context=context, question=question)
                    if params.intent == 'summarize'
                    else FIND_SPECIFIC_PROMPT.format(context=context, question=question)
                )

            logger.info(f"Calling LLM for intent={params.intent}")
            # acomplete sends system="" which the API now rejects; send the base as the system message.
            user_content = "\n\n".join(
                [QA_USER_LEAD_IN, prompt.removeprefix(QA_SYSTEM_BASE).strip(), QA_USER_REMINDER])
            response = await self._llm.achat([
                ChatMessage(role="system", content=QA_SYSTEM_RECORDS if framed else QA_SYSTEM_BASE),
                ChatMessage(role="user", content=user_content),
            ])
            raw_answer = (response.message.content or "").strip()
            if not raw_answer:
                return TokenizedAnswerEvent(answer=ERROR_MESSAGE)
            # Only a leading marker counts: a filter reply quoting our reminder also contains it.
            if not raw_answer.startswith(ANSWER_MARKER):
                logger.warning("Answer does not start with %s — treating as blocked", ANSWER_MARKER)
                return TokenizedAnswerEvent(answer=BLOCKED_REPLY_MESSAGE.format(raw=raw_answer))
            answer = raw_answer.removeprefix(ANSWER_MARKER).strip()
            if not answer:
                return TokenizedAnswerEvent(answer=ERROR_MESSAGE)
            if (response.raw or {}).get("stop_reason") == "max_tokens":
                logger.warning("Answer truncated at max_tokens for intent=%s", params.intent)
                answer += "\n\n" + ANSWER_TRUNCATED_WARNING
            logger.info(f"Getting response:{answer}")
            return TokenizedAnswerEvent(answer=answer)
        except Exception as e:
            logger.error(f"LLM generation error: {e}")
            if is_netfree_block(e):  # K7
                return TokenizedAnswerEvent(answer=netfree_message("anthropic"))
            if is_out_of_credit(e):
                return TokenizedAnswerEvent(answer=credit_message("anthropic"))
            return TokenizedAnswerEvent(answer=ERROR_MESSAGE)

    @step
    async def reidentify_step(self, ctx: Context, ev: TokenizedAnswerEvent) -> StopEvent:
        try:
            reid_map = load_reid_map(self._reid_map_path)
        except Exception:
            logger.warning("Re-id map missing during Q&A")
            final = ev.answer + '\n\n' + REID_MAP_MISSING_WARNING
            return StopEvent(result=final)

        final = reidentify_text(reid_map, ev.answer)
        logger.info("Answer generated and re-identified")
        return StopEvent(result=final)


async def run_query(
    question: str,
    patient_id: str,
    config: AppConfig,
    db_path: str,
    pinecone_index,
    reid_map_path: str,
) -> str:
    workflow = QueryWorkflow(
        config=config,
        db_path=db_path,
        pinecone_index=pinecone_index,
        reid_map_path=reid_map_path,
        timeout=120,
    )
    result = await workflow.run(question=question, patient_id=patient_id)
    return result
