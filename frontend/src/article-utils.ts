import { parseKoreanTime } from "./utils/dates"
import type { ArticleMarker } from "./types"

export function categoryClass(category?: string | null) {
  if (category && ["생활", "행사·문화", "복지·건강", "주거·도시환경", "경제·상권", "교육·지역행정"].includes(category)) return "life"
  if (category === "정치") return "politics"
  if (category === "사건사고") return "incident"
  if (category === "교통") return "traffic"
  return "other"
}

export function articleKey(marker: ArticleMarker) {
  if (marker.event) return marker.event.id
  if (marker.id.startsWith("mention-event-")) return marker.id
  return marker.article.url ?? marker.article.title ?? marker.id
}

export function uniqueArticleCount(markers: ArticleMarker[]) {
  return new Set(markers.map(articleKey)).size
}

export function uniqueArticleMarkers(markers: ArticleMarker[]) {
  return Array.from(new Map(markers.map((marker) => [articleKey(marker), marker])).values())
}

export type ArticleSortOrder = "newest" | "oldest" | "most"

export function sortArticles(markers: ArticleMarker[], order: ArticleSortOrder = "newest") {
  const publishedTime = (marker: ArticleMarker) => {
    const sourceTimes = marker.event?.steps.flatMap((step) =>
      step.sources.map((source) => parseKoreanTime(source.published_at)),
    ).filter(Number.isFinite) ?? []
    const times = sourceTimes.length ? sourceTimes : [parseKoreanTime(marker.article.published_at)].filter(Number.isFinite)
    if (!times.length) return Number.NEGATIVE_INFINITY
    return order === "oldest" ? Math.min(...times) : Math.max(...times)
  }
  return [...markers].sort((left, right) => {
    if (order === "most") {
      const countDifference = (right.event?.article_count ?? 1) - (left.event?.article_count ?? 1)
      if (countDifference) return countDifference
    }
    const leftTime = publishedTime(left)
    const rightTime = publishedTime(right)
    if (leftTime === rightTime) return 0
    if (!Number.isFinite(leftTime)) return 1
    if (!Number.isFinite(rightTime)) return -1
    return order === "oldest" ? leftTime - rightTime : rightTime - leftTime
  })
}

export function sortByNewest(markers: ArticleMarker[]) {
  return sortArticles(markers)
}
