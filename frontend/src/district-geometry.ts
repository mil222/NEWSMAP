import type { BoundaryGeometry } from "./types"

export type MapBounds = { west: number; south: number; east: number; north: number }

export function paddedBounds(bounds: MapBounds): MapBounds {
  const width = bounds.east - bounds.west, height = bounds.north - bounds.south
  return { west: bounds.west - width, east: bounds.east + width,
           south: bounds.south - height, north: bounds.north + height }
}

export function containsBounds(outer: MapBounds, inner: MapBounds) {
  return inner.west >= outer.west && inner.east <= outer.east &&
    inner.south >= outer.south && inner.north <= outer.north
}

export function districtBounds(geometry: BoundaryGeometry) {
  const polygons = geometry.type === "Polygon"
    ? [geometry.coordinates as number[][][]]
    : geometry.coordinates as number[][][][]
  let west = Infinity, south = Infinity, east = -Infinity, north = -Infinity
  for (const polygon of polygons) for (const ring of polygon) for (const [lng, lat] of ring) {
    west = Math.min(west, lng); east = Math.max(east, lng)
    south = Math.min(south, lat); north = Math.max(north, lat)
  }
  return { west, south, east, north }
}

function inRing(lng: number, lat: number, ring: number[][]): boolean {
  let inside = false
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [ax, ay] = ring[j]
    const [bx, by] = ring[i]
    if ((ay > lat) !== (by > lat) && lng < (bx - ax) * (lat - ay) / (by - ay) + ax) {
      inside = !inside
    }
  }
  return inside
}

export function containsDistrictPoint(geometry: BoundaryGeometry, lng: number, lat: number): boolean {
  const polygons = geometry.type === "Polygon"
    ? [geometry.coordinates as number[][][]]
    : geometry.coordinates as number[][][][]
  return polygons.some(([outer, ...holes]) =>
    outer && inRing(lng, lat, outer) && !holes.some((ring) => inRing(lng, lat, ring)),
  )
}
