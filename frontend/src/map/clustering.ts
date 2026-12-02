import type { ArticleMarker } from "../types"
import { uniqueArticleCount } from "../article-utils"
import { CLUSTER_LEVEL_OFFSET, districtRegions } from "./config"

export type CoordinateCluster = {
  markers: ArticleMarker[]
  count: number
  latitude: number
  longitude: number
}

function distanceInMeters(a: ArticleMarker, b: ArticleMarker) {
  const earthRadius = 6_371_000
  const toRadians = (value: number) => (value * Math.PI) / 180
  const latitudeDelta = toRadians(b.lat - a.lat)
  const longitudeDelta = toRadians(b.lng - a.lng)
  const latitudeA = toRadians(a.lat)
  const latitudeB = toRadians(b.lat)
  const haversine =
    Math.sin(latitudeDelta / 2) ** 2 +
    Math.cos(latitudeA) * Math.cos(latitudeB) * Math.sin(longitudeDelta / 2) ** 2
  return earthRadius * 2 * Math.atan2(Math.sqrt(haversine), Math.sqrt(1 - haversine))
}

const districtAliases = new Map(
  Object.keys(districtRegions).flatMap(district => [
    [district, district] as const,
    [district.slice(0, -1), district] as const,
  ]),
)

function normalizeDistrict(value?: string | null) {
  const text = value?.trim()
  if (!text) return undefined
  const name = text.replace(/^서울(?:특별시|시)?\s+/, "").trim()
  return districtAliases.get(name) ?? text
}

export function districtName(marker: ArticleMarker) {
  if (marker.district) return marker.district
  const address = marker.matched?.road_address_name || marker.matched?.address_name || ""
  const districtFromAddress = address.match(/서울(?:특별시)?\s+([가-힣]+구)/)?.[1]
  const sido = marker.location.sido
  const district = marker.matched?.sigungu_nm ?? marker.location.sigungu
  if (sido && !sido.startsWith("서울") && district) return `${sido} ${district}`
  return normalizeDistrict(marker.matched?.sigungu_nm)
    ?? normalizeDistrict(marker.location.sigungu)
    ?? normalizeDistrict(districtFromAddress)
    ?? "구 미확인"
}

function groupBy(markers: ArticleMarker[], keyFor: (marker: ArticleMarker) => string) {
  const groups = new Map<string, ArticleMarker[]>()
  markers.forEach((marker) => {
    const key = keyFor(marker)
    const group = groups.get(key) ?? []
    group.push(marker)
    groups.set(key, group)
  })
  return Array.from(groups.values())
}

// A marker is admitted only when it is close to the group's moving center.
// This avoids the long "chain" clusters produced by single-link clustering.
function splitByRadius(markers: ArticleMarker[], radiusMeters: number) {
  const groups: ArticleMarker[][] = []
  const sums: { lat: number; lng: number }[] = []
  markers.forEach((marker) => {
    let closestGroupIndex = -1
    let closestDistance = Number.POSITIVE_INFINITY
    groups.forEach((group, groupIndex) => {
      const center = {
        ...group[0],
        lat: sums[groupIndex].lat / group.length,
        lng: sums[groupIndex].lng / group.length,
      }
      const distance = distanceInMeters(marker, center)
      if (distance <= radiusMeters && distance < closestDistance) {
        closestGroupIndex = groupIndex
        closestDistance = distance
      }
    })
    if (closestGroupIndex >= 0) {
      groups[closestGroupIndex].push(marker)
      sums[closestGroupIndex].lat += marker.lat
      sums[closestGroupIndex].lng += marker.lng
    } else {
      groups.push([marker])
      sums.push({ lat: marker.lat, lng: marker.lng })
    }
  })
  return groups
}

function splitParents(parents: ArticleMarker[][], radiusMeters: number) {
  return parents.flatMap((parent) => splitByRadius(parent, radiusMeters))
}

// 16km 권역 → 8km 세부 권역 → 4km 시·도. 하위 묶음은 상위 권역을 넘지 않는다.
const provinceRegions: Record<string, readonly [string, string]> = {
  서울: ["수도권", "서울·인천"], 인천: ["수도권", "서울·인천"], 경기: ["수도권", "경기"],
  대전: ["충청권", "대전·세종·충남"], 세종: ["충청권", "대전·세종·충남"],
  충남: ["충청권", "대전·세종·충남"], 충북: ["충청권", "충북"],
  광주: ["호남권", "광주·전남"], 전남: ["호남권", "광주·전남"], 전북: ["호남권", "전북"],
  부산: ["영남권", "부산·울산·경남"], 울산: ["영남권", "부산·울산·경남"], 경남: ["영남권", "부산·울산·경남"],
  대구: ["영남권", "대구·경북"], 경북: ["영남권", "대구·경북"],
  강원: ["강원권", "강원"], 제주: ["제주권", "제주"],
}

export function provinceName(marker: ArticleMarker) {
  for (const value of [marker.location.sido, marker.district, marker.matched?.road_address_name, marker.matched?.address_name]) {
    const name = value?.trim().replace(/^충청/, "충").replace(/^전라/, "전").replace(/^경상/, "경")
    const province = name?.match(/^(서울|인천|경기|대전|세종|충남|충북|광주|전남|전북|부산|울산|경남|대구|경북|강원|제주)/)?.[1]
    if (province) return province
  }
  const district = districtName(marker)
  return districtRegions[district] ? "서울" : district
}

export function isSeoulMarker(marker: ArticleMarker) {
  return provinceName(marker) === "서울"
}

export function clusterHierarchy(markers: ArticleMarker[], level: number) {
  if (level >= 14) {
    const known = markers.filter(marker => provinceName(marker) in provinceRegions)
    const unknown = markers.filter(marker => !(provinceName(marker) in provinceRegions))
    return [...groupBy(known, provinceName), ...splitByRadius(unknown, 100_000)]
  }
  const seoul = markers.filter(isSeoulMarker)
  const outside = markers.filter(marker => !isSeoulMarker(marker))
  let geographic = [outside].filter(group => group.length > 0)
  for (const [threshold, radius] of [[14, 100_000], [13, 50_000], [12, 25_000], [11, 12_000], [10, 6_000], [9, 3_000], [8, 1_300], [7, 400]]) {
    if (level <= threshold) geographic = splitParents(geographic, radius)
  }
  return [...seoulHierarchy(seoul, level), ...geographic]
}

function seoulHierarchy(markers: ArticleMarker[], level: number) {
  if (!markers.length) return []
  if (level >= 11) return groupBy(markers, marker => {
    const province = provinceName(marker)
    const region = provinceRegions[province]
    return level >= 14 ? province : level >= 13 ? region?.[0] ?? province : level === 12 ? region?.[1] ?? province : province
  })

  const regions = groupBy(markers, (marker) => {
    const district = districtName(marker)
    return districtRegions[district] ?? district
  })
  if (level === 10) return regions

  const districts = regions.flatMap((region) => groupBy(region, districtName))
  if (level === 9) return districts

  const neighborhoods = splitParents(districts, 1_300)
  if (level === 8) return neighborhoods

  return splitParents(neighborhoods, 400)
}

// 기존 4km 안쪽의 권역·구·동 클러스터 확대 단계를 유지한다.
export function clusteringLevel(mapLevel: number) {
  return mapLevel + CLUSTER_LEVEL_OFFSET
}

export function groupSameLocation(markers: ArticleMarker[]) {
  const parents = markers.map((_, index) => index)
  const find = (index: number): number => {
    if (parents[index] !== index) parents[index] = find(parents[index])
    return parents[index]
  }
  const union = (left: number, right: number) => {
    const leftRoot = find(left)
    const rightRoot = find(right)
    if (leftRoot !== rightRoot) parents[rightRoot] = leftRoot
  }
  const normalized = (value?: string | null) => value?.replace(/\s+/g, "").toLowerCase() ?? ""
  const names = markers.map((marker) => ({ facility: normalized(marker.location.facility_name), dong: normalized(marker.location.eupmyeondong), district: districtName(marker) }))
  const sameNamedLocation = (left: number, right: number) => {
    const leftFacility = names[left].facility
    const rightFacility = names[right].facility
    if (leftFacility || rightFacility) {
      return Boolean(leftFacility && leftFacility === rightFacility)
    }

    const leftDong = names[left].dong
    const rightDong = names[right].dong
    return Boolean(
      leftDong &&
      leftDong === rightDong &&
      names[left].district === names[right].district,
    )
  }

  for (let left = 0; left < markers.length; left += 1) {
    for (let right = left + 1; right < markers.length; right += 1) {
      if (sameNamedLocation(left, right) || distanceInMeters(markers[left], markers[right]) <= 20) {
        union(left, right)
      }
    }
  }

  const locationGroups = new Map<number, ArticleMarker[]>()
  markers.forEach((marker, index) => {
    const root = find(index)
    const group = locationGroups.get(root) ?? []
    group.push(marker)
    locationGroups.set(root, group)
  })
  return Array.from(locationGroups.values())
}

export function summarizeCluster(markers: ArticleMarker[]): CoordinateCluster {
  return {
    markers,
    count: uniqueArticleCount(markers),
    latitude: markers.reduce((sum, marker) => sum + marker.lat, 0) / markers.length,
    longitude: markers.reduce((sum, marker) => sum + marker.lng, 0) / markers.length,
  }
}
