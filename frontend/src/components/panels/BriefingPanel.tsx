import { useEffect, useMemo, useState } from 'react'
import { createPortal } from 'react-dom'
import BriefingDonut from './BriefingDonut'
import ResizableKpiPanel from './ResizableKpiPanel'
import BriefingCard, { type WeeklyCard } from './BriefingCard'
import type { ArticleMarker } from '../../types'
import { districtCategoryCounts } from '../../utils/map-kpi'

type BriefingPanelProps = { district: string; mapMarkers: ArticleMarker[]; dateTarget: HTMLDivElement | null; chartTarget: HTMLDivElement | null; preferNewsList: boolean }
function monthDay(date: string) {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(date)
  return match ? `${Number(match[2])}월 ${Number(match[3])}일` : date
}

type Dashboard = {
  status: 'ready' | 'pending'
  district: string
  week_start: string
  week_end: string
  event_count: number
  article_count: number
  category_events: { category: string; count: number }[]
  weekly?: WeeklyCard | { overview: string }
}
export default function BriefingPanel({ district, mapMarkers, dateTarget, chartTarget, preferNewsList }: BriefingPanelProps) {
  const briefingOpen = !preferNewsList
  const [result, setResult] = useState<Dashboard | null>(null)
  const [error, setError] = useState(false)
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    setError(false)
    fetch(`/api/briefing?district=${encodeURIComponent(district)}`, { signal: controller.signal })
      .then(response => {
        if (!response.ok) throw new Error('briefing unavailable')
        return response.json() as Promise<Dashboard>
      })
      .then(data => { if (!controller.signal.aborted) setResult(data) })
      .catch(() => { if (!controller.signal.aborted) setError(true) })
    return () => controller.abort()
  }, [district, attempt])
  const data = result?.district === district ? result : null
  const categories = useMemo(() => districtCategoryCounts(mapMarkers, district), [mapMarkers, district])
  const total = categories.reduce((sum, item) => sum + item.count, 0)
  const content = <div className={`briefing-stack${briefingOpen ? ' briefing-stack--open' : ''}`} aria-live="polite">
    {briefingOpen && <div className="briefing-stack__scroll">
    {error ? <p className="briefing-stack__status">브리핑을 불러오지 못했습니다. <button onClick={() => setAttempt(n => n + 1)}>다시 시도</button></p>
      : !data ? <p className="briefing-stack__status">{district} 소식을 불러오는 중입니다…</p>
      : data.status === 'pending' ? <p className="briefing-stack__status">{district}의 새 브리핑이 아직 생성되지 않았습니다.</p>
      : <>
        {data.weekly && 'paragraphs' in data.weekly
          ? <BriefingCard district={district} start={data.week_start} end={data.week_end} weekly={data.weekly} />
          : <p className="briefing-stack__status">{district}의 새 주간 브리핑을 준비하고 있습니다.</p>}
      </>}
    </div>}
    <ResizableKpiPanel label={`${district} 지도 기준 카테고리별 뉴스`}>
      <h2>서울시 {district}</h2>
      {total === 0 && <p className="briefing-note">지도에 표시된 뉴스 묶음이 없습니다.</p>}
      <BriefingDonut categories={categories} />
    </ResizableKpiPanel>
  </div>
  return <>
    {data?.status === 'ready' && dateTarget && createPortal(<p className="briefing-period">
      <time dateTime={data.week_start}>{monthDay(data.week_start)}</time> ~ <time dateTime={data.week_end}>{monthDay(data.week_end)}</time>
    </p>, dateTarget)}
    {!preferNewsList && <section className="briefing-mobile" aria-label={`${district} 주간 브리핑`}>{content}</section>}
    {!preferNewsList && chartTarget && createPortal(content, chartTarget)}
  </>
}
