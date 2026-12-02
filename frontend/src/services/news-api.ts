import type { DistrictBoundaryResponse, MarkerResponse } from "../types"

let markerRequest: Promise<MarkerResponse> | null = null
let districtBoundaryRequest: Promise<DistrictBoundaryResponse> | null = null

// 사용자가 표시 제외를 요청한 소식의 원문 URL. 원본 데이터는 보존합니다.
const excludedArticleUrls = new Set([
  "https://n.news.naver.com/mnews/article/014/0005585409",
  "https://n.news.naver.com/mnews/article/032/0003474457",
  "https://n.news.naver.com/mnews/article/421/0009211238",
  "https://n.news.naver.com/mnews/article/016/0002707437",
  "https://n.news.naver.com/mnews/article/584/0000039562",
  "https://n.news.naver.com/mnews/article/421/0009211156",
])

export function deduplicateSameArticleLocation(markers: MarkerResponse["markers"]) {
  const seen = new Set<string>()
  return [...markers].sort((a, b) => Number(Boolean(b.event)) - Number(Boolean(a.event))).filter(marker => {
    const location = marker.location
    const place = location.facility_name || location.eupmyeondong
    if (!place) return true
    const district = location.sigungu || marker.matched?.sigungu_nm || marker.district
    if (!district) return true
    const where = [location.sido, district, place].map(value => (value ?? "").replace(/\s+/g, "")).join("|")
    const urls = marker.event?.steps.flatMap(step => step.sources.map(source => source.url)) ?? (marker.article.url ? [marker.article.url] : [])
    const keys = urls.filter(Boolean).map(url => `${where}|${url}`)
    if (!marker.event && keys.some(key => seen.has(key))) return false
    keys.forEach(key => seen.add(key))
    return true
  })
}

export function loadMarkers() {
  if (!markerRequest) {
    markerRequest = fetch("/api/markers")
      .then(async (response) => {
        const payload = (await response.json()) as MarkerResponse
        if (!response.ok) throw new Error(payload.error ?? "마커 API 요청에 실패했습니다.")
        const markers = deduplicateSameArticleLocation(payload.markers.filter(marker => {
          if (marker.article.url && excludedArticleUrls.has(marker.article.url)) return false
          const sources = marker.event?.steps.flatMap(step => step.sources) ?? []
          return !sources.length || !sources.every(source => excludedArticleUrls.has(source.url))
        }))
        return { ...payload, markers, stats: { ...payload.stats, resolved: markers.length } }
      })
      .catch((error) => {
        markerRequest = null
        throw error
      })
  }
  return markerRequest
}

export function loadDistrictBoundaries() {
  if (!districtBoundaryRequest) {
    districtBoundaryRequest = fetch("/api/district-boundaries")
      .then(async (response) => {
        const payload = (await response.json()) as DistrictBoundaryResponse
        if (!response.ok) throw new Error(payload.error ?? "지역 경계를 불러오지 못했습니다.")
        return payload
      })
      .catch((error) => {
        districtBoundaryRequest = null
        throw error
      })
  }
  return districtBoundaryRequest
}
