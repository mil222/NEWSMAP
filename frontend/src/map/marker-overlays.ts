import type { ArticleMarker } from "../types"
import { categoryClass, uniqueArticleMarkers } from "../article-utils"
import type { CoordinateCluster } from "./clustering"

export function isRepresentativeLocation(markers: ArticleMarker[]) {
  return markers.length > 0 && markers.every(({ location_method }) =>
    location_method === "district_representative" || location_method === "admin_dong_representative" || location_method === "legal_dong_representative",
  )
}

export function createLocationMarker(
  markers: ArticleMarker[],
  select: (element: HTMLDivElement, markers: ArticleMarker[]) => void,
) {
  const articles = uniqueArticleMarkers(markers)
  const categories = new Set(articles.map((marker) => categoryClass(marker.article.category)))
  const markerCategory = categories.size === 1 ? categories.values().next().value : "other"
  const representative = articles[0]
  const root = document.createElement("div")
  root.className = "location-marker-overlay"
  root.style.setProperty("--marker-size", articles.length < 10 ? "36px" : articles.length < 100 ? "46px" : "56px")

  const button = document.createElement("button")
  button.type = "button"
  const approximate = isRepresentativeLocation(markers)
  button.className = `location-marker location-marker--${markerCategory}${approximate ? " location-marker--approximate" : ""}`
  const name = representative.location.facility_name ?? representative.location.eupmyeondong ?? representative.location.sigungu ?? "위치 미확인"
  const label = `${name}${approximate ? " 대략적 위치" : ""} 기사 ${articles.length}개`
  button.title = label
  button.setAttribute("aria-label", `${label}. 기사 목록 보기`)
  const count = document.createElement("strong")
  count.textContent = String(articles.length)
  button.append(count)
  button.onclick = (event) => {
    event.stopPropagation()
    select(root, articles)
  }

  root.append(button)
  return root
}

export function createCoordinateCluster(
  cluster: CoordinateCluster,
  select: (element: HTMLButtonElement, markers: ArticleMarker[]) => void,
) {
  const button = document.createElement("button")
  button.type = "button"
  button.className = "coordinate-cluster"
  button.style.setProperty("--marker-size", cluster.count < 10 ? "36px" : cluster.count < 100 ? "46px" : "56px")
  button.title = `이 지역 기사 ${cluster.count}개`
  button.setAttribute("aria-label", `이 지역 기사 ${cluster.count}개. 기사 목록 보기`)

  const count = document.createElement("strong")
  count.textContent = String(cluster.count)
  button.append(count)
  button.onclick = (event) => {
    event.stopPropagation()
    select(button, uniqueArticleMarkers(cluster.markers))
  }
  return button
}
