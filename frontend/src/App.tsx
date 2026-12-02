import { useCallback, useMemo, useState } from "react"
import { articleKey, sortByNewest, uniqueArticleMarkers } from "./article-utils"
import ArticlePanel from "./components/panels/ArticlePanel"
import MapStatus from "./components/map/MapStatus"
import DistrictLabel from "./components/map/DistrictLabel"
import NavigationBar from "./components/navigation/NavigationBar"
import type { ArticleMarker, NewsSearchSuggestion, PublicationDateRange } from "./types"
import { districtName } from "./map/clustering"
import { useNewsMap } from "./hooks/useNewsMap"
import { NEWS_CATEGORIES, type NewsCategory } from "./components/panels/CategoryFilters"

export default function App() {
  const [chartTarget, setChartTarget] = useState<HTMLDivElement | null>(null)
  const [filterTarget, setFilterTarget] = useState<HTMLDivElement | null>(null)
  const [briefingMenuOpen, setBriefingMenuOpen] = useState(false)
  const [briefingDistrict, setBriefingDistrict] = useState<string | null>(null)
  const [searchQuery, setSearchQuery] = useState("")
  const [searchCompleted, setSearchCompleted] = useState(false)
  const [publicationDate, setPublicationDate] = useState<PublicationDateRange | null>(null)
  const [lockedDistrict, setLockedDistrict] = useState<string | null>(null)
  const [visibleCategories, setVisibleCategories] = useState<Set<NewsCategory>>(() => new Set(NEWS_CATEGORIES))
  const {
    mapElementRef, mapError, markerData, kpiMarkers, markerError, markersLoading, publicationDates,
    highlightedDistrict, displayedMarkers, focusDistrictHandlerRef, focusNewsHandlerRef, articlePanelVisible, selectedMarkerKey, preferNewsList, districtClickRequest, selectedDistrictMarker,
  } = useNewsMap(setSearchQuery, setSearchCompleted, visibleCategories, publicationDate, lockedDistrict, setLockedDistrict)
  const selectLocation = useCallback((marker: ArticleMarker) => focusNewsHandlerRef.current(articleKey(marker)), [focusNewsHandlerRef])

  const newsSuggestions: NewsSearchSuggestion[] = useMemo(() => markerData
    ? sortByNewest(uniqueArticleMarkers(markerData.markers))
        .filter((marker) => Boolean(marker.article.title))
        .map((marker) => ({
          id: articleKey(marker),
          title: marker.article.title ?? "제목 없음",
          source: marker.article.source ?? "출처 미상",
          articleCount: marker.event?.article_count ?? 1,
          searchLocation: [districtName(marker), marker.location.eupmyeondong, marker.location.facility_name,
            marker.matched?.place_name, marker.matched?.address_name, marker.matched?.road_address_name].filter(Boolean).join(" "),
          location: [
            districtName(marker) === "구 미확인" ? "" : districtName(marker),
            marker.location.facility_name ?? marker.location.eupmyeondong,
          ].filter(Boolean).join(" "),
        }))
        .sort((left, right) => right.articleCount - left.articleCount)
    : [], [markerData])

  const selectBriefingDistrict = (district: string) => {
    setSearchQuery("")
    setSearchCompleted(false)
    setBriefingDistrict(district)
    setBriefingMenuOpen(false)
    focusDistrictHandlerRef.current(district)
  }

  return (
    <main className="app-shell">
      <NavigationBar
        filterTargetRef={setFilterTarget}
        publicationDates={publicationDates}
        publicationDate={publicationDate}
        onPublicationDateChange={setPublicationDate}
        menuOpen={briefingMenuOpen}
        selectedDistrict={briefingDistrict}
        searchQuery={searchQuery}
        newsSuggestions={newsSuggestions}
        onToggleMenu={() => setBriefingMenuOpen((open) => !open)}
        onCloseMenu={() => setBriefingMenuOpen(false)}
        onSelectDistrict={selectBriefingDistrict}
        onSearchQueryChange={(query) => {
          setSearchQuery(query)
          if (!query) {
            setSearchCompleted(false)
          }
        }}
        onSearchFocus={() => {
          if (!searchCompleted) return
          setSearchQuery("")
          setSearchCompleted(false)
        }}
        onSearch={() => {
          const query = searchQuery.trim()
          setSearchCompleted(Boolean(query))
          setBriefingMenuOpen(false)
        }}
        onSelectSuggestion={(news) => {
          setSearchQuery(news.title)
          setSearchCompleted(true)
          setBriefingMenuOpen(false)
          setBriefingDistrict(null)
          focusNewsHandlerRef.current(news.id)
        }}
      />
      <div className="content-layout">
        <section className="map-section" aria-label="카카오 지도">
          <div ref={mapElementRef} className="map-canvas" />
          <div className="map-briefing-chart-slot" ref={setChartTarget} />
          <DistrictLabel district={lockedDistrict ?? highlightedDistrict} locked={lockedDistrict !== null}
            onToggle={() => setLockedDistrict(lockedDistrict ? null : highlightedDistrict)} />

          {mapError && <div className="error-toast">{mapError}</div>}
          <MapStatus loading={markersLoading} error={markerError} />
        </section>

        {articlePanelVisible && <ArticlePanel
          filterTarget={filterTarget}
          chartTarget={chartTarget}
          districtClickRequest={districtClickRequest}
          selectedDistrictMarker={selectedDistrictMarker}
          preferNewsList={preferNewsList}
          selectedMarkerKey={selectedMarkerKey}
          briefingDistrict={lockedDistrict ?? highlightedDistrict}
          visibleCategories={visibleCategories}
          setVisibleCategories={setVisibleCategories}
          markers={displayedMarkers}
          mapMarkers={kpiMarkers}
          onSelectLocation={selectLocation}
        />}
      </div>
    </main>
  )
}
