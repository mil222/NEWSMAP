import { useEffect, useRef, useState, type Dispatch, type SetStateAction } from "react"
import type { ArticleMarker, MarkerResponse, PublicationDateRange } from "../types"
import { articleKey, uniqueArticleMarkers } from "../article-utils"
import { OverlayPool } from "../map/overlay-pool"
import { availablePublicationDates, filterPublicationDate } from "../utils/publication-filter"
import { containsBounds, containsDistrictPoint, districtBounds, paddedBounds, type MapBounds } from "../district-geometry"
import { filterCategory, type NewsCategory } from "../components/panels/CategoryFilters"
import { loadMarkers, loadDistrictBoundaries } from "../services/news-api"
import { loadKakaoMaps } from "../map/kakao-loader"
import { clusterHierarchy, clusteringLevel, districtName, groupSameLocation, isSeoulMarker, provinceName, summarizeCluster } from "../map/clustering"
import { createLocationMarker, createCoordinateCluster, isRepresentativeLocation } from "../map/marker-overlays"
import { applyDistrictStyle, districtPolygonPaths } from "../map/district-overlays"
import { DISTRICT_FOCUS_LEVEL, DISTRICT_MARKER_OFFSETS, LOCATION_HIERARCHY_LEVEL, LOCATION_MAP_LEVEL } from "../map/config"

export function useNewsMap(
  setSearchQuery: Dispatch<SetStateAction<string>>,
  setSearchCompleted: Dispatch<SetStateAction<boolean>>,
  visibleCategories: ReadonlySet<NewsCategory>,
  publicationDate: PublicationDateRange | null,
  lockedDistrict: string | null,
  setLockedDistrict: Dispatch<SetStateAction<string | null>>,
) {
  const javaScriptKey = import.meta.env.VITE_KAKAO_JAVASCRIPT_KEY?.trim() ?? ""
  const mapElementRef = useRef<HTMLDivElement | null>(null)
  const mapRef = useRef<kakao.maps.Map | null>(null)
  const initialBoundsSetRef = useRef(false)
  const categoriesRef = useRef(visibleCategories)
  const dateRef = useRef(publicationDate)
  const lockedDistrictRef = useRef(lockedDistrict)
  const [publicationDates, setPublicationDates] = useState<string[]>([])
  const refreshCategoriesRef = useRef<(() => void) | null>(null)
  const overlaysRef = useRef<kakao.maps.CustomOverlay[]>([])
  const districtPolygonsRef = useRef<kakao.maps.Polygon[]>([])
  const districtPolygonsByNameRef = useRef(new Map<string, kakao.maps.Polygon[]>())
  const selectedDistrictNameRef = useRef<string | null>(null)
  const focusDistrictHandlerRef = useRef<(district: string) => void>(() => {})
  const focusNewsHandlerRef = useRef<(articleId: string) => void>(() => {})
  const [mapReady, setMapReady] = useState(false)
  const [mapError, setMapError] = useState("")
  const [markerData, setMarkerData] = useState<MarkerResponse | null>(null)
  const [kpiMarkers, setKpiMarkers] = useState<ArticleMarker[]>([])
  const [selectedMarkers, setSelectedMarkers] = useState<ArticleMarker[]>([])
  const [districtClickRequest, setDistrictClickRequest] = useState(0)
  const [selectedDistrictMarker, setSelectedDistrictMarker] = useState(false)
  const [viewportMarkers, setViewportMarkers] = useState<ArticleMarker[]>([])
  const [viewportPanelVisible, setViewportPanelVisible] = useState(false)
  const [preferNewsList, setPreferNewsList] = useState(false)
  const [centerDistrict, setCenterDistrict] = useState<string | null>(null)
  const [highlightedDistrict, setHighlightedDistrict] = useState<string | null>(null)
  const [markerError, setMarkerError] = useState("")
  const [markersLoading, setMarkersLoading] = useState(false)

  useEffect(() => {
    categoriesRef.current = visibleCategories
    dateRef.current = publicationDate
    lockedDistrictRef.current = lockedDistrict
    const frame = requestAnimationFrame(() => refreshCategoriesRef.current?.())
    return () => cancelAnimationFrame(frame)
  }, [visibleCategories, publicationDate, lockedDistrict])

  useEffect(() => {
    const container = mapElementRef.current
    if (!javaScriptKey || !container || mapRef.current) return
    let active = true

    loadKakaoMaps(javaScriptKey)
      .then(() => {
        if (!active || mapRef.current) return
        const map = new kakao.maps.Map(container, {
          center: new kakao.maps.LatLng(37.5665, 126.978),
          level: 8,
        })
        map.setMaxLevel(12)
        mapRef.current = map
        initialBoundsSetRef.current = false
        setMapReady(true)
      })
      .catch((error: Error) => {
        if (active) setMapError(error.message)
      })

    return () => {
      active = false
      overlaysRef.current.forEach((overlay) => overlay.setMap(null))
      overlaysRef.current = []
      mapRef.current = null
      container.replaceChildren()
      setMapReady(false)
    }
  }, [javaScriptKey])

  useEffect(() => {
    const map = mapRef.current
    if (!map || !mapReady) return
    return () => {
      districtPolygonsRef.current.forEach((polygon) => polygon.setMap(null))
      districtPolygonsRef.current = []
      districtPolygonsByNameRef.current.clear()
      selectedDistrictNameRef.current = null
    }
  }, [mapReady])

  useEffect(() => {
    const map = mapRef.current
    if (!map || !mapReady) return
    let active = true
    let selectedElement: HTMLElement | null = null
    let selectedLocationOverlay: kakao.maps.CustomOverlay | null = null
    let pendingDistrictFocus: string | null = null
    let pendingNewsFocus: string | null = null
    let zoomHandler: (() => void) | null = null
    let idleHandler: (() => void) | null = null
    let mapClickHandler: (() => void) | null = null
    const districtDimPolygons: kakao.maps.Polygon[] = []
    const dimPolygonsByDistrict = new Map<string, kakao.maps.Polygon[]>()
    let disposePool = () => {}
    let visibleDimDistricts = new Set<string>()
    let dimmedDistrict: string | null = null
    let dimmedArea: MapBounds | null = null
    setMarkersLoading(true)
    setMarkerError("")

    Promise.all([loadMarkers(), loadDistrictBoundaries()])
      .then(([sourcePayload, { boundaries, provinces = [] }]) => {
        if (!active) return
        const provinceIndex = provinces.map(province => ({ ...province, bounds: districtBounds(province.geometry) }))
        sourcePayload = { ...sourcePayload, markers: sourcePayload.markers.map(marker => {
          if (marker.location.sido) return marker
          const province = provinceIndex.find(({ geometry, bounds }) => marker.lng >= bounds.west && marker.lng <= bounds.east && marker.lat >= bounds.south && marker.lat <= bounds.north && containsDistrictPoint(geometry, marker.lng, marker.lat))
          return province ? { ...marker, location: { ...marker.location, sido: province.name } } : marker
        }) }
        const boundaryIndex = boundaries.map(boundary => ({ boundary, bounds: districtBounds(boundary.geometry) }))
        const boundaryByName = new Map(boundaries.map(boundary => [boundary.sigungu_nm, boundary]))
        const boundaryAt = (lng: number, lat: number) => boundaryIndex.find(({ boundary, bounds }) =>
          lng >= bounds.west && lng <= bounds.east && lat >= bounds.south && lat <= bounds.north &&
          containsDistrictPoint(boundary.geometry, lng, lat))?.boundary
        setPublicationDates(availablePublicationDates(sourcePayload.markers))
        setKpiMarkers(sourcePayload.markers)
        const getFilteredMarkers = () => filterPublicationDate(sourcePayload.markers, dateRef.current)
          .filter((marker) => categoriesRef.current.has(filterCategory(marker.article.briefing_category)))
          .filter((marker) => !lockedDistrictRef.current || districtName(marker) === lockedDistrictRef.current)
        const getFilterVersion = () => [...categoriesRef.current].sort().join("|") + ":" + JSON.stringify([dateRef.current, lockedDistrictRef.current])
        const filteredMarkers = getFilteredMarkers()
        let payload = { ...sourcePayload, markers: filteredMarkers, stats: { ...sourcePayload.stats, resolved: filteredMarkers.length } }
        overlaysRef.current.forEach((overlay) => overlay.setMap(null))
        const bounds = new kakao.maps.LatLngBounds()
        const locationOverlayByElement = new Map<HTMLElement, kakao.maps.CustomOverlay>()
        const locationMarkerElements = new Map<string, {
          element: HTMLDivElement
          marker: ArticleMarker
        }>()
        const districtMarkerElements = new Map<string, HTMLButtonElement>()
        const districtCenters = new Map(boundaries.map((boundary) => [
          boundary.sigungu_nm,
          {
            lng: boundary.center.coordinates[0] + (DISTRICT_MARKER_OFFSETS[boundary.sigungu_nm]?.lng ?? 0),
            lat: boundary.center.coordinates[1] + (DISTRICT_MARKER_OFFSETS[boundary.sigungu_nm]?.lat ?? 0),
          },
        ]))

        const setSelectedDistrict = (district: string | null) => {
          // From 500 m through maximum zoom, highlight the center district only.
          if (map.getLevel() > DISTRICT_FOCUS_LEVEL) {
            district = null
          } else if (lockedDistrictRef.current && map.getLevel() > 5) {
            district = lockedDistrictRef.current
          } else if (map.getLevel() <= DISTRICT_FOCUS_LEVEL - 1) {
            const center = map.getCenter()
            district = boundaryAt(center.getLng(), center.getLat())?.sigungu_nm ?? null
          }
          const previous = selectedDistrictNameRef.current
          if (previous === district) return
          if (previous && previous !== district) {
            applyDistrictStyle(districtPolygonsByNameRef.current, previous, false)
          }
          selectedDistrictNameRef.current = district
          setHighlightedDistrict(district)
          if (district) {
            if (!districtPolygonsByNameRef.current.has(district)) {
              const boundary = boundaryByName.get(district)
              if (boundary) {
                const polygons = districtPolygonPaths(boundary).map(path => new kakao.maps.Polygon({
                  map, path, strokeWeight: 1, strokeColor: "#ff0000", strokeOpacity: 0,
                  fillColor: "#f28b82", fillOpacity: 0.001, clickable: false, zIndex: 2,
                }))
                districtPolygonsByNameRef.current.set(district, polygons)
                districtPolygonsRef.current.push(...polygons)
              }
            }
            applyDistrictStyle(districtPolygonsByNameRef.current, district, true)
          }
        }

        const selectArticles = (
          element: HTMLElement,
          markers: ArticleMarker[],
          district: string | null = null,
          clearSearch = true,
        ) => {
          selectedLocationOverlay?.setZIndex(3)
          selectedElement?.classList.remove("is-selected")
          element.classList.add("is-selected")
          selectedElement = element
          selectedLocationOverlay = locationOverlayByElement.get(element) ?? null
          selectedLocationOverlay?.setZIndex(30)
          if (clearSearch) {
            setSearchQuery("")
            setSearchCompleted(false)
          }
          setSelectedDistrict(district)
          setSelectedMarkers(uniqueArticleMarkers(markers))
          setSelectedDistrictMarker(Boolean(district))
          if (district) setDistrictClickRequest((request) => request + 1)
        }

        const clearSelection = () => {
          selectedLocationOverlay?.setZIndex(3)
          selectedLocationOverlay = null
          selectedElement?.classList.remove("is-selected")
          selectedElement = null
          setSelectedDistrict(null)
          setSelectedMarkers([])
          setSelectedDistrictMarker(false)
        }

        const selectDistrictMarker = (district: string) => {
          const element = districtMarkerElements.get(district)
          if (!element) return
          updateViewportArticles()
        }

        const selectNewsMarker = (articleId: string) => {
          const target = locationMarkerElements.get(articleId)
          if (!target) return
          selectArticles(target.element, [target.marker], null, false)
        }

        const updateViewportArticles = () => {
          // 250m 축척부터는 브리핑 대신 뉴스 리스트를 기본으로 표시합니다.
          setPreferNewsList(map.getLevel() <= 5)
          if (map.getLevel() <= DISTRICT_FOCUS_LEVEL - 1) {
            setSelectedDistrict(null)
          }
          const center = map.getCenter()
          const boundary = map.getLevel() <= DISTRICT_FOCUS_LEVEL
            ? boundaryAt(center.getLng(), center.getLat())
            : undefined
          const district = map.getLevel() <= 5
            ? boundary?.sigungu_nm ?? null
            : lockedDistrictRef.current ?? (map.getLevel() === DISTRICT_FOCUS_LEVEL ? boundary?.sigungu_nm ?? null : null)
          setViewportPanelVisible(map.getLevel() <= DISTRICT_FOCUS_LEVEL &&
            (map.getLevel() <= 5 ? boundary !== undefined : lockedDistrictRef.current !== null || boundary !== undefined))
          setCenterDistrict(district)
          districtMarkerElements.forEach((element, name) => {
            element.classList.toggle("is-dimmed", district !== null && name !== district)
          })
          const shadeDistrict = map.getLevel() < DISTRICT_FOCUS_LEVEL && !lockedDistrictRef.current ? null : district
          if (shadeDistrict !== dimmedDistrict || shadeDistrict !== null) {
            const view = map.getBounds()
            const sw = view.getSouthWest(), ne = view.getNorthEast()
            const viewBounds = { west: sw.getLng(), south: sw.getLat(), east: ne.getLng(), north: ne.getLat() }
            if (shadeDistrict !== dimmedDistrict || !dimmedArea || !containsBounds(dimmedArea, viewBounds)) {
              dimmedDistrict = shadeDistrict
              dimmedArea = shadeDistrict ? paddedBounds(viewBounds) : null
              const nextVisible = new Set(boundaryIndex.filter(({ boundary: item, bounds }) =>
                dimmedArea !== null && item.sigungu_nm !== shadeDistrict &&
                bounds.east >= dimmedArea.west && bounds.west <= dimmedArea.east &&
                bounds.north >= dimmedArea.south && bounds.south <= dimmedArea.north,
              ).map(({ boundary: item }) => item.sigungu_nm))
              for (const name of visibleDimDistricts) {
                if (!nextVisible.has(name)) dimPolygonsByDistrict.get(name)?.forEach(polygon => polygon.setMap(null))
              }
              boundaryIndex.forEach(({ boundary: item }) => {
                if (!nextVisible.has(item.sigungu_nm) || visibleDimDistricts.has(item.sigungu_nm)) return
                let polygons = dimPolygonsByDistrict.get(item.sigungu_nm)
                if (!polygons) {
                  polygons = districtPolygonPaths(item).map((path) => new kakao.maps.Polygon({
                    path, strokeWeight: 0, strokeOpacity: 0,
                    fillColor: "#f3f5f2", fillOpacity: 0.25, clickable: false, zIndex: 3,
                  }))
                  dimPolygonsByDistrict.set(item.sigungu_nm, polygons)
                  districtDimPolygons.push(...polygons)
                }
                polygons.forEach((polygon) => polygon.setMap(map))
              })
              visibleDimDistricts = nextVisible
            }
          }
          if (lockedDistrictRef.current && map.getLevel() > DISTRICT_FOCUS_LEVEL) {
            clearSelection()
            setViewportMarkers([])
            return
          }
          if (district) {
            if (map.getLevel() > 5) clearSelection()
            setSelectedDistrict(district)
            const element = districtMarkerElements.get(district)
            if (element) {
              element.classList.add("is-selected")
              selectedElement = element
            }
            const visibleBounds = map.getBounds()
            setViewportMarkers(uniqueArticleMarkers(payload.markers.filter((marker) =>
              districtName(marker) === district && ((map.getLevel() > 5 && (!lockedDistrictRef.current || map.getLevel() === DISTRICT_FOCUS_LEVEL)) ||
                visibleBounds.contain(new kakao.maps.LatLng(marker.lat, marker.lng))),
            )))
            return
          }
          if (map.getLevel() <= 5) {
            setViewportMarkers([])
            return
          }
          // Show viewport news from 500 m onward, independently of district highlighting.
          if (map.getLevel() > DISTRICT_FOCUS_LEVEL - 1) {
            setViewportMarkers([])
            return
          }
          const visibleBounds = map.getBounds()
          setViewportMarkers(uniqueArticleMarkers(payload.markers.filter((marker) =>
            visibleBounds.contain(new kakao.maps.LatLng(marker.lat, marker.lng)),
          )))
        }

        type OverlayData = { markers: ArticleMarker[]; location: boolean; district: string | null; lat: number; lng: number; count: number }
        type Entry = { element: HTMLDivElement | HTMLButtonElement; overlay: kakao.maps.CustomOverlay; data: OverlayData; signature: string }
        const signatureFor = (data: OverlayData) => JSON.stringify([data.lat, data.lng, data.count, data.markers.map(marker => [articleKey(marker), marker.location_method])])
        const pool = new OverlayPool<Entry, OverlayData>(
          (data) => {
            let entry: Entry
            const content = data.location
              ? createLocationMarker(data.markers, (element) => selectArticles(element, entry.data.markers))
              : createCoordinateCluster(summarizeCluster(data.markers), (element) => selectArticles(element, entry.data.markers, entry.data.district))
            const overlay = new kakao.maps.CustomOverlay({
              position: new kakao.maps.LatLng(data.lat, data.lng), content, clickable: true,
              xAnchor: 0.5, yAnchor: 0.5, zIndex: data.location ? 3 : 4,
            })
            entry = { element: content, overlay, data, signature: signatureFor(data) }
            return entry
          },
          (entry, data) => {
            const signature = signatureFor(data)
            if (entry.signature === signature) { entry.data = data; return }
            const button = entry.element instanceof HTMLButtonElement ? entry.element : entry.element.querySelector("button")!
            const name = data.location
              ? data.markers[0].location.facility_name ?? data.markers[0].location.eupmyeondong ?? data.markers[0].location.sigungu ?? "위치 미확인"
              : "이 지역"
            const approximate = data.location && isRepresentativeLocation(data.markers)
            button.classList.toggle("location-marker--approximate", approximate)
            const label = `${name}${approximate ? " 대략적 위치" : ""} 기사 ${data.count}개`
            button.title = label
            button.setAttribute("aria-label", `${label}. 기사 목록 보기`)
            button.querySelector("strong")!.textContent = String(data.count)
            entry.element.style.setProperty("--marker-size", data.count < 10 ? "36px" : data.count < 100 ? "46px" : "56px")
            if (entry.data.lat !== data.lat || entry.data.lng !== data.lng) {
              entry.overlay.setPosition(new kakao.maps.LatLng(data.lat, data.lng))
            }
            entry.data = data
            entry.signature = signature
          },
          (entry, visible) => entry.overlay.setMap(visible ? map : null),
        )
        disposePool = () => pool.clear()
        // Cache the exact existing grouping results, rather than changing clustering semantics.
        const groupingCache = new Map<string, ArticleMarker[][]>()
        let filterVersion = getFilterVersion()
        let renderedKey = ""
        const renderOverlays = () => {
          const level = map.getLevel()
          const hierarchyLevel = clusteringLevel(level)
          const location = hierarchyLevel <= LOCATION_HIERARCHY_LEVEL
          const mode = location ? "location" : String(Math.min(hierarchyLevel, 14))
          const key = filterVersion + ":" + mode
          if (key === renderedKey) return
          clearSelection()
          let groups = groupingCache.get(key)
          if (!groups) {
            groups = (location ? groupSameLocation(payload.markers) : clusterHierarchy(payload.markers, hierarchyLevel)).filter((group) => group.length > 0)
            if (groupingCache.size >= 24) groupingCache.delete(groupingCache.keys().next().value!)
            groupingCache.set(key, groups)
          }
          locationMarkerElements.clear()
          locationOverlayByElement.clear()
          districtMarkerElements.clear()
          const entries = pool.reconcile(groups.map((markers, index) => {
            const cluster = summarizeCluster(markers)
            const district = hierarchyLevel === 9 && isSeoulMarker(markers[0]) ? districtName(markers[0]) : null
            const center = district ? districtCenters.get(district) : undefined
            const gyeonggiOffset = hierarchyLevel === 14 && provinceName(markers[0]) === "경기"
            return { key: mode + ":" + (district ?? index), data: {
              markers: uniqueArticleMarkers(markers), location, district, count: cluster.count,
              lat: (center?.lat ?? cluster.latitude) - (gyeonggiOffset ? 0.12 : 0), lng: (center?.lng ?? cluster.longitude) + (gyeonggiOffset ? 0.15 : 0),
            } }
          }))
          entries.forEach((entry) => {
            if (entry.data.location) {
              locationOverlayByElement.set(entry.element, entry.overlay)
              entry.data.markers.forEach((marker) => {
                locationMarkerElements.set(articleKey(marker), { element: entry.element as HTMLDivElement, marker })
              })
            } else if (entry.data.district) {
              districtMarkerElements.set(entry.data.district, entry.element as HTMLButtonElement)
            }
          })
          overlaysRef.current = entries.map((entry) => entry.overlay)
          renderedKey = key
          if (pendingDistrictFocus) selectDistrictMarker(pendingDistrictFocus)
          if (pendingNewsFocus) selectNewsMarker(pendingNewsFocus)
          updateViewportArticles()
        }

        refreshCategoriesRef.current = () => {
          const nextVersion = getFilterVersion()
          if (nextVersion === filterVersion) return
          filterVersion = nextVersion
          pendingNewsFocus = null
          pendingDistrictFocus = null
          const markers = getFilteredMarkers()
          payload = { ...sourcePayload, markers, stats: { ...sourcePayload.stats, resolved: markers.length } }
          renderOverlays()
          setMarkerData(payload)
        }

        if (!initialBoundsSetRef.current && payload.markers.length > 0) {
          payload.markers.forEach((marker) => bounds.extend(new kakao.maps.LatLng(marker.lat, marker.lng)))
          map.setBounds(bounds, 70, 70, 70, 70)
          initialBoundsSetRef.current = true
        }

        focusDistrictHandlerRef.current = (district) => {
          const center = districtCenters.get(district)
          if (!center) return
          pendingDistrictFocus = district
          map.setLevel(DISTRICT_FOCUS_LEVEL)
          map.setCenter(new kakao.maps.LatLng(center.lat, center.lng))
          renderOverlays()
          selectDistrictMarker(district)
        }
        focusNewsHandlerRef.current = (articleId) => {
          const target = payload.markers.find((marker) => articleKey(marker) === articleId)
          if (!target) return
          pendingDistrictFocus = null
          pendingNewsFocus = articleId
          map.setLevel(LOCATION_MAP_LEVEL)
          map.setCenter(new kakao.maps.LatLng(target.lat, target.lng))
          renderOverlays()
          selectNewsMarker(articleId)
        }
        zoomHandler = () => {
          if (map.getLevel() > DISTRICT_FOCUS_LEVEL) {
            const wasLocked = lockedDistrictRef.current !== null
            lockedDistrictRef.current = null
            setLockedDistrict(null)
            clearSelection()
            setViewportMarkers([])
            setViewportPanelVisible(false)
            if (wasLocked) refreshCategoriesRef.current?.()
          }
          renderOverlays()
        }
        idleHandler = () => {
          if (pendingNewsFocus) {
            renderOverlays()
            selectNewsMarker(pendingNewsFocus)
            pendingNewsFocus = null
          } else if (pendingDistrictFocus) {
            renderOverlays()
            selectDistrictMarker(pendingDistrictFocus)
            pendingDistrictFocus = null
          } else {
            clearSelection()
          }
          updateViewportArticles()
        }
        mapClickHandler = () => {
          clearSelection()
          updateViewportArticles()
        }
        kakao.maps.event.addListener(map, "zoom_changed", zoomHandler)
        kakao.maps.event.addListener(map, "idle", idleHandler)
        kakao.maps.event.addListener(map, "click", mapClickHandler)
        renderOverlays()
        setMarkerData(payload)
      })
      .catch((error: Error) => {
        if (active) setMarkerError(error.message)
      })
      .finally(() => {
        if (active) setMarkersLoading(false)
      })

    return () => {
      active = false
      refreshCategoriesRef.current = null
      disposePool()
      districtDimPolygons.forEach((polygon) => polygon.setMap(null))
      if (zoomHandler) kakao.maps.event.removeListener(map, "zoom_changed", zoomHandler)
      if (idleHandler) kakao.maps.event.removeListener(map, "idle", idleHandler)
      if (mapClickHandler) kakao.maps.event.removeListener(map, "click", mapClickHandler)
      focusDistrictHandlerRef.current = () => {}
      focusNewsHandlerRef.current = () => {}
      selectedDistrictNameRef.current = null
    }
  }, [mapReady, setSearchQuery, setSearchCompleted, setLockedDistrict])

  const displayedMarkers = selectedMarkers.length > 0 ? selectedMarkers : viewportMarkers
  return {
    mapElementRef, mapError, markerData, kpiMarkers, markerError, markersLoading, publicationDates,
    centerDistrict, highlightedDistrict, displayedMarkers, focusDistrictHandlerRef, focusNewsHandlerRef,
    articlePanelVisible: viewportPanelVisible || selectedMarkers.length > 0,
    preferNewsList,
    districtClickRequest, selectedDistrictMarker,
    selectedMarkerKey: selectedMarkers.map(articleKey).join("|"),
  }
}
