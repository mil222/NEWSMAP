import { useEffect, useMemo, useRef, type Dispatch, type SetStateAction } from "react"
import type { NavigationBarProps } from "../../types"
import { indexNewsSuggestions, searchNewsSuggestions } from "../../utils/news-search"

type Props = Pick<NavigationBarProps, "searchQuery" | "newsSuggestions" | "onSearchQueryChange" | "onSearchFocus" | "onSearch" | "onSelectSuggestion"> & {
  searchListOpen: boolean
  setSearchListOpen: Dispatch<SetStateAction<boolean>>
}

export default function NewsSearch({
  searchQuery, newsSuggestions, onSearchQueryChange, onSearchFocus,
  onSearch, onSelectSuggestion, searchListOpen, setSearchListOpen,
}: Props) {
  const searchRef = useRef<HTMLFormElement | null>(null)
  const searchIndex = useMemo(() => indexNewsSuggestions(newsSuggestions), [newsSuggestions])
  const visibleSuggestions = useMemo(() => searchNewsSuggestions(searchIndex, searchQuery), [searchIndex, searchQuery])

  useEffect(() => {
    if (!searchListOpen) return
    const closeOnOutsideClick = (event: PointerEvent) => {
      if (!searchRef.current?.contains(event.target as Node)) setSearchListOpen(false)
    }
    document.addEventListener("pointerdown", closeOnOutsideClick)
    return () => document.removeEventListener("pointerdown", closeOnOutsideClick)
  }, [searchListOpen, setSearchListOpen])

  const openSearch = () => {
    onSearchFocus()
    setSearchListOpen(true)
  }

  return (
    <form
      className="navigation-search"
      role="search"
      ref={searchRef}
      onSubmit={(event) => {
        event.preventDefault()
        setSearchListOpen(false)
        onSearch()
      }}
    >
      <input
        type="search"
        value={searchQuery}
        placeholder="뉴스·장소 검색"
        aria-label="뉴스 제목 또는 장소 검색"
        onChange={(event) => onSearchQueryChange(event.target.value)}
        onFocus={openSearch}
        onClick={openSearch}
      />
      <button type="submit" aria-label="검색">
        <span aria-hidden="true" />
      </button>
      {searchListOpen && visibleSuggestions.length > 0 && (
        <div className="navigation-search__dropdown">
          <p>{searchQuery.trim() ? "검색어와 관련된 뉴스" : "지금 많이 다뤄지는 뉴스"}</p>
          <ul>
            {visibleSuggestions.map((news, index) => (
              <li key={news.id}>
                <button
                  type="button"
                  onClick={() => {
                    onSelectSuggestion(news)
                    setSearchListOpen(false)
                  }}
                >
                  <div className="navigation-search__item-title-row">
                    {!searchQuery.trim() && (
                      <strong className="navigation-search__rank">{index + 1}</strong>
                    )}
                    <span className="navigation-search__item-title">{news.title}</span>
                  </div>
                  <div className="navigation-search__item-meta">
                    <small>
                      {news.articleCount > 1
                        ? `${news.source} 외 ${news.articleCount}건`
                        : news.source}
                    </small>
                    <strong className="navigation-search__item-location">{news.location}</strong>
                  </div>
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}
    </form>
  )
}
