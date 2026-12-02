export type WeeklyCard = {
  title: string
  paragraphs: { text: string; highlight: string; source_event_ids: string[]; source_url?: string | null }[]
}

function HighlightedText({ text, highlight, url }: { text: string; highlight: string; url?: string | null }) {
  const index = highlight ? text.indexOf(highlight) : -1
  if (index < 0) return <>{text}</>
  const emphasis = url && /^https?:\/\//i.test(url)
    ? <a href={url} target="_blank" rel="noopener noreferrer">{highlight}</a>
    : <mark>{highlight}</mark>
  // React escapes model text; never interpret generated HTML.
  return <>{text.slice(0, index)}{emphasis}{text.slice(index + highlight.length)}</>
}

export default function BriefingCard({ district, start, end, weekly }: {
  district: string; start: string; end: string; weekly: WeeklyCard
}) {
  return <article className="weekly-card" aria-label={`${district} 주간 브리핑`}>
    <header className="weekly-card__meta">
      <span>{district} 소식을 한눈에</span>
      <span><time dateTime={start}>{start.replaceAll('-', '. ')}</time> — <time dateTime={end}>{end.slice(5).replace('-', '. ')}</time></span>
    </header>
    <h2 className="weekly-card__title">{weekly.title}</h2>
    <div className="weekly-card__paragraphs">
      {weekly.paragraphs.map((paragraph, index) => <p key={index}>
        <HighlightedText text={paragraph.text} highlight={paragraph.highlight} url={paragraph.source_url} />
      </p>)}
    </div>
  </article>
}
