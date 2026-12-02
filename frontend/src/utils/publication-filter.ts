import type { ArticleMarker, PublicationDateRange } from "../types"
import { parseKoreanTime, formatKoreanDate } from "./dates"

export function publicationDay(value?: string | null) {
  const time = parseKoreanTime(value)
  return Number.isFinite(time) ? formatKoreanDate(time) : null
}

export function availablePublicationDates(markers: ArticleMarker[]) {
  const days = new Set<string>()
  for (const marker of markers) {
    const dates = marker.event?.steps.flatMap(step => step.sources.map(source => source.published_at)) ?? [marker.article.published_at]
    for (const date of dates) { const day = publicationDay(date); if (day) days.add(day) }
  }
  return [...days].sort()
}

// 묶음 기사도 대표 기사 날짜가 아닌 각 출처의 한국 기준 발행일로 필터링합니다.
export function filterPublicationDate(markers: ArticleMarker[], range: PublicationDateRange | null): ArticleMarker[] {
  if (!range) return markers
  const matches = (value?: string | null) => {
    const day = publicationDay(value)
    return day !== null && day >= range.start && day <= range.end
  }
  return markers.flatMap(marker => {
    if (!marker.event) return matches(marker.article.published_at) ? [marker] : []
    const steps = marker.event.steps.map(step => ({ ...step, sources: step.sources.filter(source => matches(source.published_at)) }))
      .filter(step => step.sources.length > 0)
    if (!steps.length) return []
    const sources = [...new Map(steps.flatMap(step => step.sources).map(source => [source.url, source])).values()]
    return [{ ...marker, event: { ...marker.event, steps, article_count: sources.length,
      source_count: new Set(sources.map(source => source.source).filter(Boolean)).size } }]
  })
}
