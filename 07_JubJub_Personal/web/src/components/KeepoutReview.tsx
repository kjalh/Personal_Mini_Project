// W-05 지도 금지구역: 로봇이 올린 SLAM 지도에서 자동 후보·에이전트 제안을 겹쳐 보고 적용·무시·다시 검토해요.
import { useCallback, useEffect, useRef, useState } from 'react';
import * as api from '../api/admin';
import { ApiError } from '../api/client';
import { KeepoutMap } from './KeepoutMap';
import {
  SOURCE_LABEL,
  STATUS_LABEL,
  areaChange,
  autoCandidates,
  blockedArea,
  initialKeepout,
  reviewNotice,
} from '../utils/keepout';

const POLL_MS = 4000; // 검토 중이거나 지도를 기다릴 때 다시 불러오는 간격
type Action = 'apply' | 'dismiss';

export function KeepoutReview({ robot, onBack }: { robot: api.AdminRobot; onBack: () => void }) {
  const [map, setMap] = useState<api.SlamMap | null>();
  const [error, setError] = useState('');
  const [imageUrl, setImageUrl] = useState<string>();
  const [selectedId, setSelectedId] = useState<string>();
  const [showNumbers, setShowNumbers] = useState(true);
  const [confirm, setConfirm] = useState<{ action: Action; keepout: api.Keepout }>();
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [actionError, setActionError] = useState('');

  const load = useCallback(
    async (signal?: AbortSignal) => {
      try {
        const next = await api.getSlamMap(robot.id, signal);
        setMap(next);
        setError('');
        // 고른 금지구역이 목록에 없으면(새 지도·새 제안) 처음 보여 줄 것으로 다시 골라요
        setSelectedId((id) =>
          next.keepouts.some((k) => k.id === id) && next.keepouts.find((k) => k.id === id)?.status !== 'replaced'
            ? id
            : initialKeepout(next.keepouts)?.id,
        );
      } catch (e) {
        if (signal?.aborted) return;
        if (e instanceof ApiError && e.code === 'slam_map_not_found') {
          setMap(null);
          setError('');
        } else {
          setError(e instanceof Error ? e.message : '지도를 불러오지 못했어요');
        }
      }
    },
    [robot.id],
  );

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  }, [load]);

  // 검토가 도는 동안과 아직 지도가 없을 때만 자주 다시 불러와요 (지도를 올리면 바로 보여요)
  const running = map?.review?.status === 'running';
  const waiting = running || map === null;
  useEffect(() => {
    if (!waiting) return;
    const timer = setInterval(() => void load(), POLL_MS);
    return () => clearInterval(timer);
  }, [waiting, load]);

  // 지도 그림은 지도가 바뀔 때만 받아요
  const mapId = map?.id;
  useEffect(() => {
    if (!mapId) return;
    const controller = new AbortController();
    let url: string | undefined;
    api
      .getSlamMapImage(robot.id, mapId, controller.signal)
      .then((blob) => {
        url = URL.createObjectURL(blob);
        setImageUrl(url);
      })
      .catch(() => undefined);
    return () => {
      controller.abort();
      if (url) URL.revokeObjectURL(url);
      setImageUrl(undefined);
    };
  }, [robot.id, mapId]);

  useEffect(() => {
    if (!notice) return;
    const timer = setTimeout(() => setNotice(''), 6000);
    return () => clearTimeout(timer);
  }, [notice]);

  async function decide(action: Action, keepout: api.Keepout) {
    setBusy(true);
    setActionError('');
    try {
      await (action === 'apply' ? api.applyKeepout : api.dismissKeepout)(robot.id, keepout.id);
      setConfirm(undefined);
      setNotice(
        action === 'apply'
          ? `${SOURCE_LABEL[keepout.source]} 금지구역을 적용했어요. ${robot.name}이 다음에 길찾기를 켤 때 받아요.`
          : `${SOURCE_LABEL[keepout.source]} 금지구역을 무시했어요.`,
      );
      await load();
    } catch (e) {
      setActionError(e instanceof Error ? e.message : '처리하지 못했어요');
    } finally {
      setBusy(false);
    }
  }

  async function review(keepout: api.Keepout) {
    setBusy(true);
    setActionError('');
    try {
      await api.reviewKeepout(robot.id, keepout.id);
      setNotice('검토 에이전트에게 다시 보라고 했어요.');
      await load();
    } catch (e) {
      setActionError(e instanceof Error ? e.message : '검토를 시작하지 못했어요');
    } finally {
      setBusy(false);
    }
  }

  const auto = map ? autoCandidates(map.keepouts) : undefined;
  const selected = map?.keepouts.find((k) => k.id === selectedId);
  const reviewInfo = reviewNotice(map?.review ?? null);
  // 대체된 것은 기록이라 아래에 흐리게 보여요
  const cards = map
    ? [...map.keepouts].sort((a, b) => Number(a.status === 'replaced') - Number(b.status === 'replaced'))
    : [];

  return (
    <div className="ko">
      <div className="dr-head">
        <div className="dr-title">
          <button className="dr-back" onClick={onBack}>
            <img src="/icons/back-left.svg" width="17.28" height="17.28" alt="" />
            로봇 목록
          </button>
          <h1>{robot.name} 지도 금지구역</h1>
        </div>
        {map ? (
          <p className="ko-meta">
            {map.name} · {when(map.createdAt)} 올림 · {round(map.width * map.resolution)}m ×{' '}
            {round(map.height * map.resolution)}m
          </p>
        ) : null}
      </div>

      <div className="banner banner-yellow">
        <span>
          <img src="/icons/banner-bot-yellow.svg" width="28.08" height="28.08" alt="" />
        </span>
        <strong>
          라이다에 다리만 찍히는 벤치·테이블을 금지구역으로 막아, 로봇이 갈 수 없는 곳에 들어가지 않게 해요.
        </strong>
      </div>

      {error ? (
        <div className="error-panel" role="alert">
          <p>{error}</p>
          <button className="button soft" onClick={() => void load()}>
            다시 시도
          </button>
        </div>
      ) : null}
      {map === undefined && !error ? (
        <p className="loading" role="status">
          지도를 불러오고 있어요…
        </p>
      ) : null}
      {map === null ? (
        <section className="board ko-empty">
          <h2>아직 올린 지도가 없어요</h2>
          <p>{robot.name}이 SLAM으로 지도를 만들어 올리면 여기에 바로 보이고, 금지구역 후보가 자동으로 생겨요.</p>
        </section>
      ) : null}

      {map ? (
        <>
          {reviewInfo ? (
            <p className={`ko-review ko-review-${reviewInfo.tone}`} role="status">
              {reviewInfo.tone === 'info' ? <span className="ko-spinner" aria-hidden="true" /> : null}
              {reviewInfo.text}
            </p>
          ) : null}
          {notice ? (
            <p className="rl-notice" role="status">
              {notice}
            </p>
          ) : null}
          {actionError && !confirm ? (
            <p className="rq-error" role="alert">
              {actionError}
            </p>
          ) : null}
          <div className="ko-body">
            <section className="board ko-map-card" aria-label="지도">
              <div className="ko-map-head">
                <h2 className="board-title">
                  {selected ? `${SOURCE_LABEL[selected.source]} · ${STATUS_LABEL[selected.status]}` : '지도'}
                </h2>
                {auto && selected?.id !== auto.id ? (
                  <label className="ko-toggle">
                    <input type="checkbox" checked={showNumbers} onChange={(e) => setShowNumbers(e.target.checked)} />
                    자동 후보 번호
                  </label>
                ) : null}
              </div>
              <KeepoutMap
                map={map}
                imageUrl={imageUrl}
                selected={selected}
                auto={selected?.id === auto?.id ? selected : auto}
                showNumbers={showNumbers || selected?.id === auto?.id}
              />
              <ul className="ko-legend">
                <li>
                  <i className="ko-legend-zone" />
                  막는 곳
                </li>
                <li>
                  <i className="ko-legend-candidate" />
                  자동 후보 (번호는 에이전트 설명의 번호예요)
                </li>
                <li>
                  <i className="ko-legend-wall" />
                  벽·장애물
                </li>
              </ul>
            </section>

            <section className="ko-list" aria-label="금지구역 목록">
              {cards.length === 0 ? <p className="muted">이 지도의 금지구역이 없어요.</p> : null}
              {cards.map((k) => (
                <article
                  key={k.id}
                  className={`ko-card ${k.id === selectedId ? 'on' : ''} ${k.status === 'replaced' ? 'old' : ''}`}
                >
                  <button
                    className="ko-card-pick"
                    aria-pressed={k.id === selectedId}
                    onClick={() => setSelectedId(k.id)}
                  >
                    <span className="ko-card-head">
                      <strong>{SOURCE_LABEL[k.source]}</strong>
                      <span className={`ko-status ko-${k.status}`}>{STATUS_LABEL[k.status]}</span>
                    </span>
                    <span className="ko-card-meta">
                      금지구역 {k.rects.length}개 · 막는 바닥 {blockedArea(k.blockedCells, map.resolution)}m²
                      {areaChange(k, auto, map.resolution) ? ` · ${areaChange(k, auto, map.resolution)}` : ''}
                    </span>
                    {k.summary ? <span className="ko-summary">{k.summary}</span> : null}
                    <span className="ko-time">
                      {when(k.createdAt)} 만듦{k.decidedAt ? ` · ${when(k.decidedAt)} 처리` : ''}
                    </span>
                  </button>
                  {k.status === 'proposed' ? (
                    <div className="ko-actions">
                      <button
                        className="rq-button rq-primary"
                        disabled={busy || running}
                        title={running ? '에이전트 검토가 끝난 뒤 적용할 수 있어요' : undefined}
                        onClick={() => {
                          setActionError('');
                          setConfirm({ action: 'apply', keepout: k });
                        }}
                      >
                        적용
                      </button>
                      <button
                        className="rq-button rq-light"
                        disabled={busy}
                        onClick={() => {
                          setActionError('');
                          setConfirm({ action: 'dismiss', keepout: k });
                        }}
                      >
                        무시
                      </button>
                      {k.source !== 'manual' ? (
                        <button
                          className="rq-button rq-light"
                          disabled={busy || running}
                          title={running ? '검토가 끝난 뒤 누를 수 있어요' : undefined}
                          onClick={() => void review(k)}
                        >
                          {k.source === 'agent' ? '다시 검토' : '에이전트 검토'}
                        </button>
                      ) : null}
                    </div>
                  ) : null}
                  {k.status === 'applied' ? (
                    <p className="ko-applied">로봇이 길찾기를 켤 때 이 금지구역을 받아 써요.</p>
                  ) : null}
                </article>
              ))}
            </section>
          </div>
        </>
      ) : null}

      {confirm ? (
        <ConfirmDialog
          action={confirm.action}
          keepout={confirm.keepout}
          robotName={robot.name}
          running={running}
          busy={busy}
          error={actionError}
          onClose={() => {
            if (!busy) setConfirm(undefined);
          }}
          onConfirm={() => void decide(confirm.action, confirm.keepout)}
        />
      ) : null}
    </div>
  );
}

function ConfirmDialog({
  action,
  keepout,
  robotName,
  running,
  busy,
  error,
  onClose,
  onConfirm,
}: {
  action: Action;
  keepout: api.Keepout;
  robotName: string;
  running: boolean;
  busy: boolean;
  error: string;
  onClose: () => void;
  onConfirm: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const el = dialog.current;
    el?.showModal();
    return () => el?.close();
  }, []);
  const label = SOURCE_LABEL[keepout.source];
  return (
    <dialog
      ref={dialog}
      className="rq-dialog"
      aria-labelledby="keepout-confirm-title"
      onCancel={(e) => {
        e.preventDefault();
        onClose();
      }}
    >
      <div className="rq-body">
        <header className="rq-title">
          <h2 id="keepout-confirm-title">
            {action === 'apply' ? `${label} 금지구역을 적용할까요?` : `${label} 금지구역을 무시할까요?`}
          </h2>
          <p>
            {action === 'apply'
              ? `${robotName}이 다음에 길찾기를 켤 때 금지구역 ${keepout.rects.length}개를 받아요. 지금 적용 중인 금지구역은 대체돼요.`
              : '무시해도 지금 적용 중인 금지구역은 그대로예요.'}
          </p>
        </header>
        {running && action === 'apply' ? (
          <div className="rq-info">
            <strong>검토 에이전트가 지도를 보고 있어요</strong>
            <p>검토가 끝난 뒤 적용할 수 있어요.</p>
          </div>
        ) : running && keepout.source === 'auto' ? (
          <div className="rq-info">
            <strong>검토 에이전트가 이 후보를 보고 있어요</strong>
            <p>지금 처리하면 에이전트 제안은 저장되지 않아요.</p>
          </div>
        ) : null}
        {error ? (
          <p className="rq-error" role="alert">
            {error}
          </p>
        ) : null}
        <footer className="rq-footer">
          <button type="button" className="rq-button rq-light rq-tall" disabled={busy} onClick={onClose}>
            취소
          </button>
          <button
            type="button"
            className={`rq-button rq-tall ${action === 'apply' ? 'rq-primary' : 'rq-danger'}`}
            disabled={busy || (running && action === 'apply')}
            onClick={onConfirm}
          >
            {busy ? '처리 중…' : action === 'apply' ? '적용하기' : '무시하기'}
          </button>
        </footer>
      </div>
    </dialog>
  );
}

const round = (n: number) => Math.round(n * 10) / 10;
function when(iso: string) {
  // 시간대가 빠진 시각(로컬 SQLite 시연 DB)은 서버가 UTC로 저장한 것이라 UTC로 읽어요
  const d = new Date(/(Z|[+-]\d\d:?\d\d)$/i.test(iso) ? iso : `${iso}Z`);
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getMonth() + 1}월 ${d.getDate()}일 ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
