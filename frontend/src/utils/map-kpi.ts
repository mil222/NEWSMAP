import { uniqueArticleMarkers } from "../article-utils"
import { districtName } from "../map/clustering"
import type { ArticleMarker } from "../types"
import { NEWS_CATEGORIES, filterCategory } from "./news-categories"

// Receive the map's filtered markers, not the selected card or saved weekly counts.
export function districtCategoryCounts(markers: ArticleMarker[], district: string) {
  const counts = new Map(NEWS_CATEGORIES.map(category => [category, 0]))
  for (const marker of uniqueArticleMarkers(markers.filter(marker => districtName(marker) === district))) {
    const category = filterCategory(marker.article.briefing_category)
    counts.set(category, counts.get(category)! + 1)
  }
  return NEWS_CATEGORIES.map(category => ({ category, count: counts.get(category)! }))
}
