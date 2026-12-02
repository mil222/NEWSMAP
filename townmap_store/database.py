from __future__ import annotations

import json
import os
from contextlib import contextmanager
from townmap_config import PROJECT_ROOT as ROOT

import psycopg

ACTIVE = ROOT / 'data' / 'townmap_active.json'


def connect():
    from townmap_config import _load_local_env
    _load_local_env()
    return psycopg.connect(os.getenv('TOWNMAP_DATABASE_URL', ''), autocommit=True, connect_timeout=10)


def active_dataset():
    from townmap_config import _load_local_env
    _load_local_env()
    value = os.getenv('TOWNMAP_DATASET', '').strip()
    if value:
        return value
    if ACTIVE.exists():
        return json.loads(ACTIVE.read_text(encoding='utf-8'))['dataset']
    return '1005'


def activate(dataset):
    ACTIVE.parent.mkdir(parents=True, exist_ok=True)
    temporary = ACTIVE.with_suffix('.tmp')
    temporary.write_text(json.dumps({'dataset': dataset}, ensure_ascii=False), encoding='utf-8')
    temporary.replace(ACTIVE)


SCHEMA = '''
CREATE SCHEMA IF NOT EXISTS townmap;
CREATE TABLE IF NOT EXISTS townmap.processed_articles (
 dataset TEXT NOT NULL, url TEXT NOT NULL, article JSONB NOT NULL, result JSONB NOT NULL,
 input_order BIGINT NOT NULL, candidates JSONB NOT NULL DEFAULT '{}',
 state JSONB NOT NULL DEFAULT '{}', PRIMARY KEY(dataset,url)
);
CREATE TABLE IF NOT EXISTS townmap.events (
 event_id UUID PRIMARY KEY, dataset TEXT NOT NULL, title TEXT NOT NULL,
 representative_url TEXT NOT NULL, event_data JSONB NOT NULL DEFAULT '{}',
 marker JSONB, district TEXT, place_name TEXT, briefing_category TEXT, unresolved JSONB,
 FOREIGN KEY(dataset,representative_url) REFERENCES townmap.processed_articles(dataset,url)
);
CREATE INDEX IF NOT EXISTS townmap_events_dataset ON townmap.events(dataset);
CREATE TABLE IF NOT EXISTS townmap.mention_articles (
 dataset TEXT NOT NULL, url TEXT NOT NULL, article JSONB NOT NULL,
 prompt_version TEXT NOT NULL, model_group TEXT NOT NULL,
 PRIMARY KEY(dataset, url)
);
CREATE TABLE IF NOT EXISTS townmap.mentions (
 id UUID PRIMARY KEY, dataset TEXT NOT NULL, article_url TEXT NOT NULL,
 item_order INTEGER NOT NULL, item JSONB NOT NULL,
 UNIQUE(dataset, article_url, item_order),
 FOREIGN KEY(dataset, article_url) REFERENCES townmap.mention_articles(dataset, url)
);
CREATE TABLE IF NOT EXISTS townmap.mention_candidates (
 source_id UUID NOT NULL REFERENCES townmap.mentions(id),
 candidate_id UUID NOT NULL REFERENCES townmap.mentions(id),
 rank INTEGER NOT NULL CHECK (rank > 0),
 similarity DOUBLE PRECISION NOT NULL,
 PRIMARY KEY(source_id, candidate_id),
 UNIQUE(source_id, rank),
 CHECK (source_id <> candidate_id)
);
CREATE TABLE IF NOT EXISTS townmap.mention_events (
 event_id UUID PRIMARY KEY, dataset TEXT NOT NULL, representative_id UUID NOT NULL REFERENCES townmap.mentions(id),
 event_data JSONB NOT NULL
);
CREATE TABLE IF NOT EXISTS townmap.mention_event_members (
 event_id UUID NOT NULL REFERENCES townmap.mention_events(event_id) ON DELETE CASCADE,
 mention_id UUID NOT NULL REFERENCES townmap.mentions(id),
 PRIMARY KEY(event_id, mention_id), UNIQUE(mention_id)
);
CREATE TABLE IF NOT EXISTS townmap.mention_maps (
 dataset TEXT PRIMARY KEY, payload JSONB NOT NULL
);
CREATE TABLE IF NOT EXISTS townmap.event_steps (
 step_id UUID PRIMARY KEY, event_id UUID NOT NULL REFERENCES townmap.events(event_id) ON DELETE CASCADE,
 display_order INTEGER NOT NULL, data JSONB NOT NULL, UNIQUE(event_id,step_id)
);
CREATE TABLE IF NOT EXISTS townmap.event_articles (
 event_id UUID NOT NULL REFERENCES townmap.events(event_id) ON DELETE CASCADE,
 url TEXT NOT NULL, article_order INTEGER NOT NULL, step_id UUID, article JSONB NOT NULL,
 PRIMARY KEY(event_id,url),
 FOREIGN KEY(event_id,step_id) REFERENCES townmap.event_steps(event_id,step_id)
);
CREATE TABLE IF NOT EXISTS townmap.weekly_briefings (
 dataset TEXT NOT NULL, district TEXT NOT NULL, article_count INTEGER NOT NULL,
 event_count INTEGER NOT NULL, category_events JSONB NOT NULL,
 overview TEXT, highlights JSONB, details JSONB NOT NULL DEFAULT '{}',
 PRIMARY KEY(dataset,district)
);
ALTER TABLE townmap.weekly_briefings ADD COLUMN IF NOT EXISTS title TEXT;
ALTER TABLE townmap.weekly_briefings ADD COLUMN IF NOT EXISTS paragraphs JSONB;
ALTER TABLE townmap.weekly_briefings ADD COLUMN IF NOT EXISTS input_hash TEXT;
ALTER TABLE townmap.weekly_briefings ADD COLUMN IF NOT EXISTS prompt_version TEXT;
ALTER TABLE townmap.weekly_briefings ADD COLUMN IF NOT EXISTS model JSONB;
UPDATE townmap.weekly_briefings SET
 title=details->'weekly_record'->>'title', paragraphs=details->'weekly_record'->'paragraphs',
 input_hash=details->'weekly_record'->>'input_hash',
 prompt_version=details->'weekly_record'->>'version', model=details->'weekly_record'->'model'
 WHERE title IS NULL AND details->'weekly_record' ? 'paragraphs';
'''


def initialize(connection):
    with connection.transaction():
        connection.execute(SCHEMA)
        connection.execute('CREATE EXTENSION IF NOT EXISTS vector')
        connection.execute('''CREATE TABLE IF NOT EXISTS public.news_embeddings (
            url TEXT PRIMARY KEY, vector vector(1024) NOT NULL)''')
        connection.execute('''CREATE TABLE IF NOT EXISTS townmap.mention_embeddings (
            mention_id UUID PRIMARY KEY REFERENCES townmap.mentions(id),
            vector vector(1024) NOT NULL)''')




@contextmanager
def dataset_lock(connection,dataset):
    key='townmap:'+dataset
    if not connection.execute('SELECT pg_try_advisory_lock(hashtextextended(%s,0))',(key,)).fetchone()[0]:
        raise ValueError('같은 데이터셋을 다른 프로세스가 처리 중입니다')
    try:
        yield
    finally:
        connection.execute('SELECT pg_advisory_unlock(hashtextextended(%s,0))',(key,))
