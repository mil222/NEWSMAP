"""Run preprocessing, embeddings, timelines, maps and briefings in order."""
import asyncio
from contextlib import ExitStack
import json
import os
from townmap_config import PROJECT_ROOT as ROOT
from .database import connect, initialize, active_dataset, activate, dataset_lock
from .repository import load_articles, flattened, load_events, store_results, dataset_counts
from news_embeddings.embedding import embed
from news_embeddings.search import search
from news_timelines.pipeline import timeline
from news_map.pipeline import prepare_map
from news_briefing.weekly import briefings, rebrief

def publish(connection,dataset,events,articles,client=None,*,max_tokens=8192):
    payload,districts,expanded=prepare_map(connection,events,articles)
    rows=briefings(connection,dataset,events,articles,expanded,client,max_tokens=max_tokens) if client else []
    store_results(connection,dataset,events,payload,districts,rows)
    return {'events':len(events),'markers':len(payload['markers']),'visible_articles':len(expanded),'district_briefings':len(rows)}


def run(args, dataset):
    with ExitStack() as stack:
        connection=stack.enter_context(connect())
        initialize(connection)
        if args.stage in ('mention-preprocess','mention-embed','mention-search','mention-timeline','mention-publish'):
            from news_preprocessor.mention_pipeline import preprocess, embed_mentions, search_mentions
            from news_preprocessor.input import load_articles as load_input_articles
            from townmap_config import _load_local_env, preprocessing_key_env
            _load_local_env()
            if args.stage not in ('mention-search','mention-publish'):
                key_env = preprocessing_key_env(args.model_group) if args.stage == 'mention-preprocess' else 'OPENAI_API_KEY'
                if not os.getenv(key_env, '').strip():
                    raise ValueError(f'{key_env} 환경변수가 필요합니다')
            stack.enter_context(dataset_lock(connection, 'mentions:' + dataset))
            if args.stage == 'mention-preprocess':
                from euler.llm import Router
                if not args.router_config.is_file():
                    raise ValueError('라우터 설정 파일을 찾을 수 없습니다')
                router = Router.standalone(args.router_config, tenant_id='local')
                async def extract():
                    try:
                        return await preprocess(connection, dataset, load_input_articles(args.database, limit=args.limit), router, args.model_group)
                    finally:
                        await router.close()
                result = asyncio.run(extract())
            elif args.stage in ('mention-embed','mention-timeline'):
                from openai import OpenAI
                from news_embeddings.embedding import BASE_URL
                client = stack.enter_context(OpenAI(base_url=BASE_URL, api_key=os.environ['OPENAI_API_KEY'], timeout=args.timeout, max_retries=args.retries))
                if args.stage == 'mention-embed':
                    result = embed_mentions(connection, dataset, client, batch_size=args.batch_size)
                else:
                    from news_timelines.mention_pipeline import timeline_mentions
                    result = timeline_mentions(connection, dataset, client, threshold=args.threshold,
                                               stop_after=args.stop_after, max_tokens=args.max_tokens, restart=args.restart)
            elif args.stage == 'mention-search':
                result = search_mentions(connection, dataset, top_k=args.top_k)
            else:
                from news_map.mention_pipeline import publish_mentions
                result = asyncio.run(publish_mentions(connection, dataset))
                if args.activate:
                    activate(dataset)
            print(json.dumps(result, ensure_ascii=False))
            return 0
        stack.enter_context(dataset_lock(connection,dataset))
        if args.stage=='migrate':
            from .migrate import migrate
            migrate(connection,publish=args.activate)
            return 0
        if args.stage=='status':
            counts=dataset_counts(connection,dataset)
            print(json.dumps({'dataset':dataset,'active_dataset':active_dataset(),**counts},ensure_ascii=False,indent=2))
            return 0
        if args.stage=='briefing':
            from news_briefing.model import open_briefing_model
            client=stack.enter_context(open_briefing_model())
            report=rebrief(connection,dataset,client,max_tokens=args.max_tokens,
                district=args.district,highlights=args.highlights,summary_only=not args.refresh_categories)
            print(json.dumps(report,ensure_ascii=False))
            if report.get('failed_districts'):
                return 1
            if args.activate:
                activate(dataset)
            return 0
        if args.stage in ('run','preprocess'):
            from townmap_config import preprocessing_key_env
            key_env=preprocessing_key_env(args.model_group)
            if not os.getenv(key_env,'').strip():
                raise ValueError(f'{key_env} 환경변수가 필요합니다')
            if args.stage=='run' and not os.getenv('OPENAI_API_KEY','').strip():
                raise ValueError('후속 사내 임베딩·타임라인에는 OPENAI_API_KEY 환경변수가 필요합니다')
            from news_preprocessor.worker import RunOptions,run_preprocessing
            result=asyncio.run(run_preprocessing(RunOptions(database=args.database,dataset=dataset,
                output=ROOT/'data'/'logs'/'preprocessing.jsonl',router_config=args.router_config,
                model_group=args.model_group,batch_size=args.batch_size,concurrency=args.concurrency,
                retries=args.retries,request_timeout_seconds=args.timeout,max_output_tokens=args.max_tokens)))
            print(json.dumps(result,ensure_ascii=False))
            if result.get('failed') or result.get('interrupted'):
                raise ValueError('전처리 실패/중단이 있어 다음 단계를 실행하지 않습니다. 같은 명령으로 재개하세요')
        client=None
        if args.stage in ('run','embed','timeline'):
            from openai import OpenAI
            from news_timelines.core import BASE_URL
            key=os.getenv('OPENAI_API_KEY','').strip()
            if not key:
                raise ValueError('기존 사내 OPENAI_API_KEY 환경변수가 필요합니다')
            client=stack.enter_context(OpenAI(base_url=BASE_URL,api_key=key,timeout=args.timeout,max_retries=args.retries))
        if args.stage in ('run','embed'):
            print(json.dumps(embed(connection,dataset,client,batch_size=args.batch_size if args.stage=='embed' else 16,refresh=args.refresh),ensure_ascii=False))
        if args.stage in ('run','search'):
            print(json.dumps(search(connection,dataset,top_k=args.top_k),ensure_ascii=False))
        if args.stage in ('run','timeline'):
            events,articles=timeline(connection,dataset,client,candidate_set=args.candidate_set,
                threshold=args.threshold,stop_after=args.stop_after,max_tokens=args.max_tokens,restart=args.restart)
        elif args.stage=='publish':
            events=load_events(dataset,connection=connection)
            articles=flattened(load_articles(dataset,connection=connection))
        if args.stage in ('run','timeline','publish'):
            briefing_client=None
            if not args.no_briefing:
                from news_briefing.model import open_briefing_model
                briefing_client=stack.enter_context(open_briefing_model())
            print(json.dumps(publish(connection,dataset,events,articles,briefing_client,max_tokens=args.max_tokens),ensure_ascii=False))
            if args.activate:
                activate(dataset)
        return 0
