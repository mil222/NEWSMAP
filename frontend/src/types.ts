export type ArticleMarker = {
  event?: TimelineEvent
  id: string
  district?: string
  lat: number
  lng: number
  location_method:
    | "kakao_keyword"
    | "kakao_keyword_shortened"
    | "admin_dong_representative"
    | "legal_dong_representative"
    | "district_representative"
  location: {
    sido?: string | null
    sigungu?: string | null
    eupmyeondong?: string | null
    facility_name?: string | null
  }
  matched?: {
    place_name?: string | null
    address_name?: string | null
    road_address_name?: string | null
    sigungu_nm?: string | null
  }
  article: {
    source?: string | null
    title?: string | null
    url?: string | null
    published_at?: string | null
    summary?: string | null
    category?: string | null
    briefing_category?: string | null
  }
}

export type MarkerResponse = {
  markers: ArticleMarker[]
  stats: {
    resolved: number
    unresolved: number
    facility_locations: number
    dong_locations: number
  }
  error?: string
}

export type BoundaryGeometry = {
  type: "Polygon" | "MultiPolygon"
  coordinates: number[][][] | number[][][][]
}

export type DistrictBoundary = {
  sigungu_cd: string
  sigungu_nm: string
  geometry: BoundaryGeometry
  center: {
    type: "Point"
    coordinates: [number, number]
  }
}

export type DistrictBoundaryResponse = {
  boundaries: DistrictBoundary[]
  seoul_boundary: BoundaryGeometry
  provinces?: { name: string; geometry: BoundaryGeometry }[]
  error?: string
}

export type TimelineEvent = {
  id: string
  kind: "merged" | "timeline"
  article_count: number
  source_count: number
  steps: {
    step_id: string
    action: string
    summary: string
    occurred_at: string | null
    date?: string | null
    order_within_date_known?: boolean
    sources: { url: string; title: string; source?: string; published_at?: string }[]
  }[]
}

export type NewsSearchSuggestion = {
  searchLocation?: string
  id: string
  title: string
  source: string
  articleCount: number
  location: string
}

export type PublicationDateRange = { start: string; end: string }

export type NavigationBarProps = {
  filterTargetRef: (element: HTMLDivElement | null) => void
  publicationDates: string[]
  publicationDate: PublicationDateRange | null
  onPublicationDateChange: (range: PublicationDateRange | null) => void
  menuOpen: boolean
  selectedDistrict: string | null
  searchQuery: string
  newsSuggestions: NewsSearchSuggestion[]
  onToggleMenu: () => void
  onCloseMenu: () => void
  onSelectDistrict: (district: string) => void
  onSearchQueryChange: (query: string) => void
  onSearchFocus: () => void
  onSearch: () => void
  onSelectSuggestion: (news: NewsSearchSuggestion) => void
}
