import type { TimelineEvent } from "../../types"
import { publicationTime, formatKoreanDate } from "../../utils/dates"

function safeUrl(url: string) {
  try { const parsed = new URL(url); return ["https:", "http:"].includes(parsed.protocol) ? url : undefined }
  catch { return undefined }
}

export default function TimelineDetails({
  event,
}: {
  event: TimelineEvent
}) {
  // 출처는 과거 발행일순, 단계는 소속 출처의 최초 발행일순으로 정렬합니다.
  const steps = event.steps.map(step => {
    const sources = [...step.sources].sort((a, b) => publicationTime(a.published_at) - publicationTime(b.published_at))
    return { ...step, sources, firstPublished: publicationTime(sources[0]?.published_at) }
  }).sort((a, b) => a.firstPublished - b.firstPublished)

  return <section className={`timeline-details${event.kind === "timeline" ? " timeline-details--timeline" : ""}`} aria-label={event.kind === "timeline" ? "사건 진행 내역" : "통합 보도"}>
    <ul className={`timeline-details__steps${event.kind === "timeline" ? " timeline-details__steps--rail" : ""}`}>
      {steps.map(step => <li key={step.step_id}>
        {event.kind === "timeline" && <time className="timeline-details__date" title={formatKoreanDate(step.firstPublished)}>
          {formatKoreanDate(step.firstPublished).replace(/^\d{4}-(\d{2})-(\d{2})$/, (_, month, day) => `${Number(month)}/${Number(day)}`)}
        </time>}
        <div className="timeline-details__step-content">
        <div className="timeline-details__step-heading">
          <strong>{step.action}</strong>
          {event.kind !== "timeline" && <time title="통합 기사 중 최초 발행일">{formatKoreanDate(step.firstPublished)}</time>}
        </div>
        <p>{step.summary}</p>
        <details>
          <summary>출처 {step.sources.length}건 보기</summary>
          <ul className="timeline-details__sources">{step.sources.map(source =>
            <li key={source.url}>
              <a href={safeUrl(source.url)} target="_blank" rel="noreferrer">{source.title}</a>
              <span>{source.source ?? "출처 미상"}{source.published_at ? ` · ${source.published_at}` : ""}</span>
            </li>)}</ul>
        </details>
        </div>
      </li>)}
    </ul>
  </section>
}
