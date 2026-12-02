from __future__ import annotations

from copy import deepcopy

from psycopg.types.json import Jsonb

import hashlib
import json

from .database import connect, initialize


def clean_record(record):
    record = deepcopy(record)
    # Rejection reason is intentionally not part of the extraction contract.
    record['result'].pop('reason', None)
    return record


def record_from_flat(article):
    fields = ('keep','category','summary','locations','action','occurred_at')
    return {'article':{k:v for k,v in article.items() if k not in fields},
            'result':{'keep':True,**{k:v for k,v in article.items() if k in fields}}}


def save_articles(connection, dataset, records, *, state=None):
    rows = []
    for order, record in records:
        record = clean_record(record)
        rows.append((dataset, record['article']['url'], Jsonb(record['article']),
                     Jsonb(record['result']), order, Jsonb(state or {})))
    with connection.transaction(), connection.cursor() as cursor:
        cursor.executemany('''INSERT INTO townmap.processed_articles
            (dataset,url,article,result,input_order,state) VALUES (%s,%s,%s,%s,%s,%s)
            ON CONFLICT(dataset,url) DO UPDATE SET article=EXCLUDED.article,
            result=EXCLUDED.result,input_order=EXCLUDED.input_order,state=EXCLUDED.state''', rows)


def load_articles(dataset, *, connection=None):
    if connection is None:
        with connect() as conn:
            return load_articles(dataset, connection=conn)
    return [{'article': a, 'result': r} for a, r in connection.execute(
        '''SELECT article,result FROM townmap.processed_articles
           WHERE dataset=%s ORDER BY input_order,url''', (dataset,))]


def flattened(records):
    return {r['article']['url']: {**r['article'], **r['result']}
            for r in records if r['result'].get('keep') is True}


def save_candidate_rows(connection, dataset, name, rows):
    count = 0
    with connection.transaction(), connection.cursor() as cursor:
        for order, row in enumerate(rows):
            url = row['article']['url']
            cursor.execute('''UPDATE townmap.processed_articles
                SET candidates=jsonb_set(candidates, ARRAY[%s]::text[], %s, true)
                WHERE dataset=%s AND url=%s''', (name, Jsonb({'row':row,'input_order':order}), dataset, url))
            if cursor.rowcount != 1:
                record = record_from_flat(row['article'])
                cursor.execute('''INSERT INTO townmap.processed_articles
                    (dataset,url,article,result,input_order,candidates,state)
                    VALUES (%s,%s,%s,%s,%s,%s,%s)''',
                    (dataset,url,Jsonb(record['article']),Jsonb(record['result']),1000000000+order,
                     Jsonb({name:{'row':row,'input_order':order}}),Jsonb({'recovered_from_candidates':name})))
            count += 1
    return count


def load_candidate_rows(connection, dataset, name):
    # Server cursor avoids materializing gigabytes of historical candidate copies.
    with connection.transaction(), connection.cursor(name='townmap_candidates') as cursor:
        cursor.itersize = 50
        cursor.execute('''SELECT candidates -> %s -> 'row' FROM townmap.processed_articles
            WHERE dataset=%s AND candidates ? %s
            ORDER BY (candidates -> %s ->> 'input_order')::bigint,url''', (name, dataset, name, name))
        for row in cursor:
            yield row[0]


def save_event(connection, dataset, event):
    meta = {k: v for k, v in event.items() if k not in ('type','title','representative_url','steps','articles','event_id')}
    with connection.transaction():
        connection.execute('''INSERT INTO townmap.events(event_id,dataset,title,representative_url,event_data)
            VALUES (%s,%s,%s,%s,%s) ON CONFLICT(event_id) DO UPDATE SET
            title=EXCLUDED.title,representative_url=EXCLUDED.representative_url,event_data=EXCLUDED.event_data
            WHERE townmap.events.dataset=EXCLUDED.dataset''',
            (event['event_id'],dataset,event['title'],event['representative_url'],Jsonb(meta)))
        owner = connection.execute('SELECT dataset FROM townmap.events WHERE event_id=%s', (event['event_id'],)).fetchone()
        if owner[0] != dataset:
            raise ValueError('Event belongs to another dataset')
        connection.execute('DELETE FROM townmap.event_articles WHERE event_id=%s', (event['event_id'],))
        connection.execute('DELETE FROM townmap.event_steps WHERE event_id=%s', (event['event_id'],))
        assignments = {}
        for i, step in enumerate(event['steps']):
            connection.execute('INSERT INTO townmap.event_steps(step_id,event_id,display_order,data) VALUES (%s,%s,%s,%s)',
                               (step['step_id'],event['event_id'],i,Jsonb(step)))
            for url in step['article_urls']:
                if url in assignments:
                    raise ValueError('Duplicate step article')
                assignments[url] = step['step_id']
        for i, article in enumerate(event['articles']):
            connection.execute('''INSERT INTO townmap.event_articles(event_id,url,article_order,step_id,article)
                VALUES (%s,%s,%s,%s,%s)''',
                (event['event_id'],article['url'],i,assignments.get(article['url']),Jsonb(article)))


def load_events(dataset, *, connection=None):
    if connection is None:
        with connect() as conn:
            return load_events(dataset, connection=conn)
    events = {}
    for eid,title,representative,meta in connection.execute(
            "SELECT event_id,title,representative_url,event_data FROM townmap.events WHERE dataset=%s ORDER BY (event_data->>'_order')::int,event_id", (dataset,)):
        events[str(eid)] = {**{k:v for k,v in meta.items() if not k.startswith('_')},'event_id':str(eid),'title':title,'representative_url':representative,'steps':[],'articles':[]}
    for eid,step in connection.execute('''SELECT s.event_id,s.data FROM townmap.event_steps s
            JOIN townmap.events e USING(event_id) WHERE e.dataset=%s ORDER BY s.event_id,s.display_order''', (dataset,)):
        events[str(eid)]['steps'].append(step)
    for eid,article in connection.execute('''SELECT a.event_id,a.article FROM townmap.event_articles a
            JOIN townmap.events e USING(event_id) WHERE e.dataset=%s ORDER BY a.event_id,a.article_order''', (dataset,)):
        events[str(eid)]['articles'].append(article)
    return list(events.values())


def save_markers(connection, dataset, payload, districts):
    events = load_events(dataset, connection=connection)
    by_url = {a['url']:e['event_id'] for e in events for a in e['articles']}
    with connection.transaction():
        connection.execute('UPDATE townmap.events SET marker=NULL,district=NULL,place_name=NULL,unresolved=NULL WHERE dataset=%s', (dataset,))
        for order,marker in enumerate(payload['markers']):
            eid = (marker.get('event') or {}).get('id') or by_url[marker['article']['url']]
            matched,location = marker.get('matched') or {},marker.get('location') or {}
            if marker['location_method'] in ('admin_dong_representative','legal_dong_representative'):
                place = matched.get('dong_nm') or location.get('eupmyeondong')
            else:
                place = matched.get('place_name') or location.get('facility_name') or location.get('eupmyeondong')
            district = districts.get(marker['id'])
            if not district:
                raise ValueError('Visible marker district missing')
            marker['district'] = district
            connection.execute('''UPDATE townmap.events SET marker=%s,district=%s,place_name=%s,
                event_data=event_data || %s WHERE dataset=%s AND event_id=%s''',
                (Jsonb(marker),district,place,Jsonb({'_marker_order':order}),dataset,eid))
        for row in payload.get('unresolved',[]):
            eid = by_url.get(row.get('url'))
            if eid:
                connection.execute('UPDATE townmap.events SET unresolved=%s WHERE dataset=%s AND event_id=%s', (Jsonb(row),dataset,eid))
        if events:
            connection.execute('UPDATE townmap.events SET event_data=event_data || %s WHERE event_id=%s',
                (Jsonb({'_map_metadata':{k:v for k,v in payload.items() if k not in ('markers','unresolved')}}),events[0]['event_id']))


def marker_response(dataset):
    with connect() as connection:
        has_mentions = connection.execute("SELECT to_regclass('townmap.mentions')").fetchone()[0]
        if has_mentions and connection.execute('SELECT EXISTS(SELECT 1 FROM townmap.mentions WHERE dataset=%s)', (dataset,)).fetchone()[0]:
            return {'_mention_live': True}
        has_mention_maps = connection.execute("SELECT to_regclass('townmap.mention_maps')").fetchone()[0]
        mention_map = connection.execute('SELECT payload FROM townmap.mention_maps WHERE dataset=%s', (dataset,)).fetchone() if has_mention_maps else None
        if mention_map:
            return mention_map[0]
        rows = connection.execute('''SELECT marker,unresolved,briefing_category,event_data FROM townmap.events
            WHERE dataset=%s ORDER BY (event_data->>'_marker_order')::int,event_id''', (dataset,)).fetchall()
    markers,unresolved = [],[]
    metadata = {}
    for marker,pending,category,data in rows:
        metadata.update(data.get('_map_metadata',{}))
        if marker:
            marker['article']['briefing_category'] = category
            markers.append(marker)
        elif pending:
            unresolved.append(pending)
    return {'markers':markers,'unresolved':unresolved,'warnings':[],
            'stats':{'resolved':len(markers),'unresolved':len(unresolved),
                     'facility_locations':sum(bool(m['location'].get('facility_name')) for m in markers),
                     'dong_locations':sum(not m['location'].get('facility_name') for m in markers)},**metadata}


def save_briefing(connection, dataset, row, weekly=None, *, update_categories=True):
    details = {k:v for k,v in row.items() if k not in
               ('district','article_count','event_count','category_events','overview','highlights','weekly_record')}
    card = weekly if weekly and 'paragraphs' in weekly else None
    if card:
        details.update({k: card[k] for k in ('week_start','week_end','input_event_ids','input_article_urls') if k in card})
    elif weekly is not None:
        # Preserve older datasets during explicit legacy imports; new generation never uses this.
        details['weekly_record'] = weekly
    overview = None if card else (weekly or row).get('overview')
    highlights = None if card else (weekly or row).get('highlights')
    with connection.transaction():
        connection.execute('''INSERT INTO townmap.weekly_briefings
            (dataset,district,article_count,event_count,category_events,overview,highlights,details,
             title,paragraphs,input_hash,prompt_version,model)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(dataset,district) DO UPDATE SET
            article_count=EXCLUDED.article_count,event_count=EXCLUDED.event_count,
            category_events=EXCLUDED.category_events,overview=EXCLUDED.overview,
            highlights=EXCLUDED.highlights,details=EXCLUDED.details,title=EXCLUDED.title,
            paragraphs=EXCLUDED.paragraphs,input_hash=EXCLUDED.input_hash,
            prompt_version=EXCLUDED.prompt_version,model=EXCLUDED.model''',
            (dataset,row['district'],row['article_count'],row['event_count'],Jsonb(row['category_events']),
             overview,Jsonb(highlights) if highlights is not None else None,Jsonb(details),
             card['title'] if card else None, Jsonb(card['paragraphs']) if card else None,
             card.get('input_hash') if card else None, card.get('version') if card else None,
             Jsonb(card.get('model',{})) if card else None))
        if update_categories:
            for topic in row.get('topics',[]):
                connection.execute('UPDATE townmap.events SET briefing_category=%s WHERE dataset=%s AND event_id=%s',
                                   (topic['category'],dataset,topic['event_id']))


def save_weekly_card(connection, dataset, weekly, category):
    """Upsert a card using existing event classifications, including after a reset."""
    save_briefing(connection, dataset, category, weekly, update_categories=False)


def briefing_response(dataset, district):
    with connect() as connection:
        row = connection.execute('''SELECT article_count,event_count,category_events,overview,highlights,details,
            title,paragraphs,input_hash,prompt_version FROM townmap.weekly_briefings
            WHERE dataset=%s AND district=%s''', (dataset,district)).fetchone()
        source_urls = {}
        if row and row[7]:
            event_ids = list(dict.fromkeys(event_id for paragraph in row[7]
                for event_id in paragraph.get('source_event_ids', [])))
            if event_ids:
                source_urls = dict(connection.execute('''SELECT event_id::text,representative_url
                    FROM townmap.events WHERE dataset=%s AND event_id=ANY(%s::uuid[])''',
                    (dataset, event_ids)).fetchall())
    if row is None:
        return {'status':'pending','district':district}
    articles,events,categories,overview,highlights,details,title,paragraphs,input_hash,version = row
    result = {'status':'ready','district':district,'article_count':articles,'event_count':events,
              'category_events':categories,**{k:details[k] for k in ('week_start','week_end','version') if k in details}}
    if title is not None and paragraphs is not None:
        linked_paragraphs = []
        for paragraph in paragraphs:
            ids = paragraph.get('source_event_ids', [])
            selected = paragraph.get('highlight_event_id')
            # 여러 출처 중 첫 번째를 임의로 선택하지 않습니다.
            if selected is None and len(ids) == 1:
                selected = ids[0]
            url = None
            if selected in ids:
                url = source_urls.get(selected)
            # Ignore URLs stored by older LLM responses; event metadata owns the link.
            linked_paragraphs.append({**{k:v for k,v in paragraph.items() if k != 'highlight_source_url'},
                                      'source_url': url})
        result['weekly'] = {'title':title,'paragraphs':linked_paragraphs,'input_hash':input_hash,'version':version}
    elif overview is not None and highlights is not None:
        weekly=details.get('weekly_record',{})
        result['weekly'] = {'overview':overview,'highlights':highlights,
                            **{k:weekly[k] for k in ('input_hash','version') if k in weekly}}
    return result



def completed(dataset, version, model):
    with connect() as connection:
        initialize(connection)
        rows=connection.execute('SELECT url,state FROM townmap.processed_articles WHERE dataset=%s',(dataset,))
        return {url for url,state in rows if not state.get('status') or
                (state.get('status') in ('kept','rejected') and state.get('prompt_version')==version and state.get('model_group')==model)}


def save_result(dataset, record, order):
    state={'status':'kept' if record.result.keep else 'rejected',
           'prompt_version':record.prompt_version,'model_group':record.model_group}
    with connect() as connection:
        save_articles(connection,dataset,[(order,{'article':record.article.model_dump(mode='json'),
                                                 'result':record.result.model_dump(mode='json')})],state=state)


def save_failure(dataset, article, order, error_type):
    with connect() as connection:
        save_articles(connection,dataset,[(order,{'article':article.reference().model_dump(mode='json'),
                                                 'result':{'keep':False}})],state={'status':'failed','error_type':error_type})


def fingerprint(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True).encode()).hexdigest()


def records_for_search(connection,dataset):
    from news_locations import is_seoul_candidate
    records={}
    for row in load_articles(dataset,connection=connection):
        a,r=row['article'],row['result']
        if r.get('keep') is not True or not is_seoul_candidate(r):
            continue
        if not all(isinstance(v,str) and v.strip() for v in (a.get('url'),a.get('title'),r.get('summary'))):
            raise ValueError('기사 URL·제목·요약이 필요합니다')
        records[a['url']]={k:{**a,**r}.get(k) for k in
            ('url','source','title','published_at','summary','category','locations','action','occurred_at')}
    return records


def current_candidates(connection,dataset,name='current'):
    if name!='current':
        yield from load_candidate_rows(connection,dataset,name)
        return
    records=records_for_search(connection,dataset)
    for url,data in connection.execute("""SELECT url,candidates->'current' FROM townmap.processed_articles
        WHERE dataset=%s AND candidates ? 'current' ORDER BY (candidates->'current'->>'input_order')::bigint,url""",(dataset,)):
        yield {'article':records[url],'candidates':[
            {'rank':c['rank'],'cosine_similarity':c['cosine_similarity'],'article':records[c['url']]}
            for c in data['neighbors']]}


def get_cache(connection,dataset):
    row=connection.execute("SELECT state->'briefing_cache' FROM townmap.processed_articles WHERE dataset=%s ORDER BY input_order,url LIMIT 1",(dataset,)).fetchone()
    return (row[0] or {}) if row else {}


def put_cache(connection,dataset,cache):
    connection.execute("""UPDATE townmap.processed_articles SET state=jsonb_set(state,'{briefing_cache}',%s)
        WHERE dataset=%s AND url=(SELECT url FROM townmap.processed_articles WHERE dataset=%s ORDER BY input_order,url LIMIT 1)""",
        (Jsonb(cache),dataset,dataset))


def store_results(connection,dataset,events,payload,districts,briefing_rows):
    # Publish all linked results together. Failed geocoding/models leave the old map intact.
    with connection.transaction():
        connection.execute('DELETE FROM townmap.weekly_briefings WHERE dataset=%s',(dataset,))
        connection.execute('DELETE FROM townmap.events WHERE dataset=%s',(dataset,))
        for order,event in enumerate(events):
            save_event(connection,dataset,{**event,'_order':order})
        save_markers(connection,dataset,payload,districts)
        for row,weekly in briefing_rows:
            save_briefing(connection,dataset,row,weekly)


def save_current_candidates(connection, dataset, rows):
    with connection.transaction():
        connection.execute("UPDATE townmap.processed_articles SET candidates=candidates-'current' WHERE dataset=%s",(dataset,))
        for order,row in enumerate(rows):
            compact={'input_order':order,'neighbors':[{'url':c['article']['url'],
                'rank':c['rank'],'cosine_similarity':c['cosine_similarity']} for c in row['candidates']]}
            connection.execute("UPDATE townmap.processed_articles SET candidates=jsonb_set(candidates,'{current}',%s) WHERE dataset=%s AND url=%s",
                (Jsonb(compact),dataset,row['article']['url']))


def load_visible_markers(connection, dataset):
    return connection.execute('SELECT marker,district FROM townmap.events WHERE dataset=%s AND marker IS NOT NULL',(dataset,)).fetchall()


def dataset_counts(connection, dataset):
    return {table:connection.execute(f'SELECT count(*) FROM townmap.{table} WHERE dataset=%s',(dataset,)).fetchone()[0]
            for table in ('processed_articles','events','weekly_briefings')}
