import { useEffect, useRef, useState } from 'react';
import type { CSSProperties, ReactNode } from 'react';

import { getClassroomPark, getClassroomRoute, pollClassroomRobots } from '@/api/classroomDemo';
import { API_URL, observeAuthToken, request, setAuthToken } from '@/api/client';
import type { Detection, RobotTask } from '@/api/robotProtocol';
import type { AssignedRobot, ManagedPark, RouteConfig } from '@/api/types';
import { useDebugFrame } from '@/hooks/useDebugFrame';
import { livePathCoords, useLivePaths } from '@/hooks/useLivePaths';
import { ClassroomCanvas } from '@/screens/map/ClassroomCanvas';
import { colors } from '@/theme';
import { isRobotFresh, referenceTargets } from '@/utils/classroomCoordinates';

import { frameIsFresh, phaseLabels, sortMetric, taskCollections } from './demoStatus';
import { selectDemoTask } from './demoTask.web';

const AUTH_MESSAGE = 'jubjub:demo-auth';
// Also accept a closing parenthesis accidentally copied after a plain-text link.
const splitMode = /^split(?:$|[)\s])/u.test(new URLSearchParams(window.location.search).get('demo') ?? '');
const embeddedMode = new URLSearchParams(window.location.search).get('demo') === 'phone';

/** Tokens stay in memory and only travel between this same-origin, known iframe and its parent. */
export function DemoEntry({ children }: { children: ReactNode }) {
  useEffect(() => {
    if (!embeddedMode || window.parent === window) return;
    return observeAuthToken((token) =>
      window.parent.postMessage({ type: AUTH_MESSAGE, token }, window.location.origin),
    );
  }, []);
  return splitMode ? <DemoSplit /> : children;
}

function DemoSplit() {
  const [controls, setControls] = useState(() => new URLSearchParams(window.location.search).get('controls') === '1');
  const phone = useRef<HTMLIFrameElement>(null);
  const video = useRef<HTMLVideoElement>(null);
  const stream = useRef<MediaStream | null>(null);
  const [sharing, setSharing] = useState(false);
  const [shareError, setShareError] = useState('');
  const [authenticated, setAuthenticated] = useState(false);
  const [park, setPark] = useState<ManagedPark | null>(null);
  const [robots, setRobots] = useState<AssignedRobot[]>([]);
  const [selectedId, setSelectedId] = useState('');
  const [route, setRoute] = useState<RouteConfig | null>(null);
  const [taskId, setTaskId] = useState<string | null>(null);
  const [taskIsCurrent, setTaskIsCurrent] = useState(false);
  const [detections, setDetections] = useState<Detection[]>([]);
  const [error, setError] = useState('');
  const [detailError, setDetailError] = useState('');
  const [now, setNow] = useState(Date.now);
  // 장소나 로봇이 바뀐 첫 화면에 이전 순찰 기록이 남지 않도록 한다.
  const [robotPark, setRobotPark] = useState(park);
  if (robotPark !== park) {
    setRobotPark(park);
    setRobots([]);
  }
  const robot = robots.find((item) => item.id === selectedId) ?? robots[0];
  const [detailRobotId, setDetailRobotId] = useState(robot?.id);
  if (detailRobotId !== robot?.id) {
    setDetailRobotId(robot?.id);
    setRoute(null);
    setTaskId(null);
    setTaskIsCurrent(false);
    setDetections([]);
    setDetailError('');
  }
  const fresh = isRobotFresh(robot, now);
  const { frame, connected } = useDebugFrame(robot?.id, authenticated);
  const telemetryFresh = connected && fresh && frameIsFresh(frame, now);
  const paths = useLivePaths(authenticated && robot ? [robot.id] : []);
  const path = robot ? paths[robot.id] : undefined;
  const collected = detailError ? null : taskCollections(detections, taskId);
  const phoneUrl = new URL(window.location.href);
  phoneUrl.search = '?demo=phone';
  phoneUrl.hash = '';

  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    const onMessage = (event: MessageEvent) => {
      if (event.origin !== window.location.origin || event.source !== phone.current?.contentWindow) return;
      if (event.data?.type !== AUTH_MESSAGE) return;
      const token = event.data.token;
      if (token !== null && (typeof token !== 'string' || token.length > 16384)) return;
      setAuthToken(token);
    };
    window.addEventListener('message', onMessage);
    const unsubscribe = observeAuthToken((token) => {
      setAuthenticated(Boolean(token));
      if (!token) {
        setPark(null);
        setError('');
      }
    });
    return () => {
      clearInterval(timer);
      window.removeEventListener('message', onMessage);
      unsubscribe();
      stream.current?.getTracks().forEach((track) => track.stop());
    };
  }, []);

  useEffect(() => {
    if (!authenticated || !API_URL) return;
    let alive = true;
    let busy = false;
    let controller: AbortController | undefined;
    const load = async () => {
      if (busy) return;
      busy = true;
      controller = new AbortController();
      const deadline = setTimeout(() => controller?.abort(), 5000);
      try {
        const value = await getClassroomPark(controller.signal);
        if (alive) {
          setPark((previous) => (JSON.stringify(previous) === JSON.stringify(value) ? previous : value));
          setError(value ? '' : '승인된 시연 장소를 찾을 수 없습니다. 앱의 담당 공원을 확인해 주세요.');
        }
      } catch (e) {
        if (alive) setError(e instanceof Error ? e.message : '서버 연결 실패');
      } finally {
        clearTimeout(deadline);
        busy = false;
      }
    };
    void load();
    const timer = setInterval(() => void load(), 10000);
    return () => {
      alive = false;
      controller?.abort();
      clearInterval(timer);
    };
  }, [authenticated]);

  useEffect(() => {
    if (!park) return;
    return pollClassroomRobots(
      park,
      (items) => {
        setRobots(items);
        setError('');
      },
      (e) => setError(e.message),
    );
  }, [park]);

  useEffect(() => {
    if (!park || !robot?.id) return;
    let alive = true;
    let busy = false;
    const robotId = robot.id;
    let controller: AbortController | undefined;
    const load = async () => {
      if (busy) return;
      busy = true;
      controller = new AbortController();
      const deadline = setTimeout(() => controller?.abort(), 5000);
      try {
        const [nextRoute, state, items, tasks] = await Promise.all([
          getClassroomRoute(park, robotId, controller.signal),
          request<{ currentTaskId: string | null }>(`/robots/${encodeURIComponent(robotId)}/state`, {
            signal: controller.signal,
          }),
          request<Detection[]>(`/robots/${encodeURIComponent(robotId)}/detections?limit=100`, {
            signal: controller.signal,
          }),
          request<RobotTask[]>(`/robots/${encodeURIComponent(robotId)}/tasks?limit=20&offset=0`, {
            signal: controller.signal,
          }),
        ]);
        if (alive) {
          const selected = selectDemoTask(state.currentTaskId, tasks);
          setRoute(nextRoute);
          setTaskId(selected?.id ?? null);
          setTaskIsCurrent(selected?.current ?? false);
          setDetections(items);
          setDetailError('');
        }
      } catch (e) {
        if (alive) setDetailError(e instanceof Error ? e.message : '순찰 기록 조회 실패');
      } finally {
        clearTimeout(deadline);
        busy = false;
      }
    };
    void load();
    const timer = setInterval(() => void load(), 3000);
    return () => {
      alive = false;
      controller?.abort();
      clearInterval(timer);
    };
  }, [park, robot?.id]);

  const stopShare = () => {
    stream.current?.getTracks().forEach((track) => track.stop());
    stream.current = null;
    if (video.current) video.current.srcObject = null;
    setSharing(false);
  };
  const sharePhone = async () => {
    setShareError('');
    if (!navigator.mediaDevices?.getDisplayMedia) {
      setShareError('화면 공유는 localhost 또는 HTTPS에서 열어 주세요. 앱 웹 화면은 계속 사용할 수 있습니다.');
      return;
    }
    try {
      const selected = await navigator.mediaDevices.getDisplayMedia({ video: true, audio: false });
      stopShare();
      stream.current = selected;
      if (video.current) {
        video.current.srcObject = selected;
        void video.current.play().catch(() => {});
      }
      selected.getVideoTracks()[0]?.addEventListener('ended', stopShare, { once: true });
      setSharing(true);
    } catch {
      setShareError('화면 공유를 시작하지 않았습니다. 다시 선택할 수 있습니다.');
    }
  };

  const sort = sortMetric(frame, detailError ? null : taskId, telemetryFresh);
  const isReport = frame?.phase === 'sort_partial' || frame?.phase === 'sort_verified';
  const showStatus = telemetryFresh && (!isReport || sort.value !== '완료 미확인');
  const phase =
    showStatus && frame?.phase
      ? (phaseLabels[frame.phase] ?? frame.phase)
      : fresh
        ? '로봇 연결됨 · 상세 상태 대기'
        : '연결 끊김 · 마지막 기록';
  return (
    <div
      className="jubjub-demo-root"
      style={{ ...styles.root, padding: controls ? '10px 16px' : '8px 12px', gap: controls ? 8 : 0 }}
    >
      <style>{`*{box-sizing:border-box}body{margin:0}button,select{font:inherit}button:focus-visible,select:focus-visible{outline:3px solid ${colors.demoFocus};outline-offset:3px}.jubjub-demo-layout{display:grid;grid-template-columns:minmax(320px,min(49.4vw,598px)) minmax(0,1fr);gap:16px;min-height:0;flex:1}@media(max-width:850px){.jubjub-demo-layout{grid-template-columns:minmax(300px,40%) minmax(360px,1fr);gap:10px}.jubjub-demo-root{overflow:auto!important;min-width:720px}}`}</style>
      {controls && (
        <header style={styles.header}>
          <div>
            <span style={styles.logo}>JUBJUB</span>
            <span style={styles.subtitle}>순찰 시연</span>
          </div>
          <div style={styles.headerRight}>
            <span
              style={{
                ...styles.badge,
                color: fresh && !error ? colors.demoOnlineText : colors.demoOfflineText,
                background: fresh && !error ? colors.demoOnlineBg : colors.demoWarningBg,
              }}
            >
              {!authenticated ? '로그인 대기' : error ? '서버 확인 필요' : fresh ? '실시간 연결' : '로봇 연결 끊김'}
            </span>
            <span>{new Date(now).toLocaleTimeString('ko-KR')}</span>
            <button
              style={styles.button}
              onClick={() => void document.documentElement.requestFullscreen?.().catch(() => {})}
            >
              전체 화면
            </button>
            <button style={styles.button} onClick={() => setControls(false)}>
              시연 화면
            </button>
          </div>
        </header>
      )}
      <main className="jubjub-demo-layout">
        <section style={styles.phoneSection} aria-label="앱과 휴대폰 화면">
          {controls && (
            <div style={styles.sectionHeading}>
              <strong>{sharing ? '선택한 공유 화면' : '앱 웹 화면'}</strong>
              <div style={styles.phoneControls}>
                <button
                  type="button"
                  style={styles.compactButton}
                  onClick={sharing ? stopShare : () => void sharePhone()}
                >
                  {sharing ? '웹 앱 보기' : '폰 창 공유'}
                </button>
                <a href={phoneUrl.toString()} target="_blank" rel="noreferrer" style={styles.link}>
                  앱 ↗
                </a>
              </div>
            </div>
          )}
          <div style={styles.phoneFrame}>
            <iframe
              ref={phone}
              title="JUBJUB 앱 웹 화면"
              src={phoneUrl.toString()}
              style={{ ...styles.iframe, visibility: sharing ? 'hidden' : 'visible' }}
            />
            <video
              ref={video}
              autoPlay
              muted
              playsInline
              style={{ ...styles.video, display: sharing ? 'block' : 'none' }}
            />
          </div>
          {controls && shareError && (
            <p role="alert" style={styles.help}>
              {shareError}
            </p>
          )}
          {controls && (
            <details style={styles.help}>
              <summary style={{ cursor: 'pointer' }}>로그인·휴대폰 연결 안내</summary>
              {sharing
                ? '사용자가 선택한 창을 표시하고 있습니다.'
                : '왼쪽 앱에서 로그인하세요. 실제 폰은 USB로 연결하고 scrcpy를 실행한 뒤 [폰 창 공유]에서 미러링 창을 선택하세요. 공유 중에도 앱의 전체 비율을 유지합니다.'}
            </details>
          )}
        </section>
        <section style={styles.mapSection} aria-label="시연 장소 실시간 지도">
          <div style={styles.sectionHeading}>
            <div>
              <strong>순찰 현황</strong>
              <span style={styles.mapSubtitle}>{park?.name ?? '실제 서버 데이터 대기'}</span>
            </div>
            {robots.length > 1 && (
              <select
                aria-label="표시할 로봇"
                value={robot?.id}
                onChange={(e) => setSelectedId(e.target.value)}
                style={styles.select}
              >
                {robots.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.name}
                  </option>
                ))}
              </select>
            )}
          </div>
          <div style={styles.status}>
            <span style={{ ...styles.dot, background: fresh ? colors.demoOnlineDot : colors.demoOfflineDot }} />
            <strong>{phase}</strong>
            <span style={styles.phaseDetail}>{showStatus ? frame?.phase_detail : ''}</span>
          </div>
          {error && (
            <div role="alert" style={styles.warning}>
              {error}
            </div>
          )}
          <div style={styles.map}>
            {park && authenticated ? (
              <ClassroomCanvas
                bounds={park.bounds}
                robots={robots}
                selectedRobotId={robot?.id}
                markers={route ? referenceTargets(route) : []}
                now={now}
                planned={fresh ? livePathCoords(path?.plan) : []}
                patrolRoute={livePathCoords(path?.route)}
                walked={livePathCoords(path?.trail)}
              />
            ) : (
              <div style={styles.empty}>
                {!API_URL
                  ? '실제 API 주소가 설정되지 않았습니다. 가상 데이터는 표시하지 않습니다.'
                  : !authenticated
                    ? '왼쪽 앱에서 로그인하면 실제 지도를 표시합니다.'
                    : '담당 장소를 불러오는 중입니다.'}
              </div>
            )}
            {park && !fresh && <span style={styles.stale}>마지막 위치 기록 · 현재 위치가 아닐 수 있습니다</span>}
          </div>
          <div style={styles.cards}>
            <Metric
              label="오른쪽 바구니 수거 기록"
              value={collected ? `${collected.right}건` : '—'}
              note={`일반·유리 · ${taskIsCurrent ? '현재' : '직전'} 순찰 기록`}
            />
            <Metric
              label="왼쪽 바구니 수거 기록"
              value={collected ? `${collected.left}건` : '—'}
              note="플라스틱·캔 · 배출 완료와 별개"
            />
            <Metric label="분리배출" value={sort.value} note={sort.note} />
          </div>
          <footer style={styles.footer}>
            <span>
              {robot?.name ?? '로봇 미선택'}
              {robot?.batteryVoltage != null ? ` · ${robot.batteryVoltage.toFixed(2)} V` : ''}
              {robot?.slamX != null && robot.slamY != null
                ? ` · x ${robot.slamX.toFixed(2)} / y ${robot.slamY.toFixed(2)} m`
                : ''}
            </span>
            <span>
              {detailError
                ? '수거 기록 조회 실패'
                : taskId
                  ? `${taskIsCurrent ? '현재' : '직전'} 순찰 #${taskId} · 최근 100건 범위`
                  : '표시할 순찰 기록 없음'}{' '}
              ·{' '}
              {robot?.lastSeenAt
                ? `마지막 수신 ${new Date(robot.lastSeenAt).toLocaleTimeString('ko-KR')}`
                : '수신 기록 없음'}
            </span>
          </footer>
        </section>
      </main>
    </div>
  );
}

function Metric({ label, value, note }: { label: string; value: string; note: string }) {
  return (
    <div style={styles.card}>
      <span style={styles.metricLabel}>{label}</span>
      <strong style={styles.metricValue}>{value}</strong>
      <small style={styles.metricNote}>{note}</small>
    </div>
  );
}

const styles: Record<string, CSSProperties> = {
  root: {
    height: '100dvh',
    minHeight: 640,
    background: colors.demoBackground,
    padding: '10px 16px',
    color: colors.demoText,
    fontFamily: 'NotoSansKR_400Regular, system-ui, sans-serif',
    display: 'flex',
    flexDirection: 'column',
    gap: 8,
    overflow: 'auto',
  },
  header: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', minHeight: 34, gap: 16 },
  logo: { fontFamily: 'Fredoka_700Bold, sans-serif', fontSize: 26, color: colors.demoLogo, letterSpacing: 1 },
  subtitle: { marginLeft: 14, fontSize: 14, color: colors.demoSubtitle },
  headerRight: { display: 'flex', alignItems: 'center', gap: 14, fontSize: 12 },
  badge: { padding: '6px 10px', borderRadius: 30, fontSize: 11, fontWeight: 700 },
  phoneSection: { display: 'flex', flexDirection: 'column', minHeight: 0, gap: 6 },
  sectionHeading: {
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'space-between',
    minHeight: 28,
    fontSize: 15,
    gap: 10,
  },
  phoneControls: { display: 'flex', alignItems: 'center', gap: 10 },
  compactButton: {
    background: colors.card,
    border: `1px solid ${colors.demoBorder}`,
    borderRadius: 8,
    padding: '5px 9px',
    color: colors.demoControlText,
    cursor: 'pointer',
    fontSize: 11,
  },
  link: { color: colors.demoLink, textDecoration: 'none', fontSize: 11 },
  phoneFrame: {
    flex: 1,
    position: 'relative',
    border: `4px solid ${colors.demoFrame}`,
    borderRadius: 20,
    overflow: 'hidden',
    background: colors.card,
    minHeight: 350,
    boxShadow: `0 10px 28px ${colors.demoShadow}`,
  },
  iframe: { width: '100%', height: '100%', border: 0, display: 'block', position: 'absolute', inset: 0 },
  video: {
    width: '100%',
    height: '100%',
    objectFit: 'contain',
    background: colors.demoVideo,
    position: 'absolute',
    inset: 0,
  },
  button: {
    background: colors.card,
    border: `1px solid ${colors.demoBorder}`,
    borderRadius: 10,
    padding: '7px 12px',
    color: colors.demoControlText,
    cursor: 'pointer',
    fontSize: 12,
  },
  help: { fontSize: 10, lineHeight: 1.6, color: colors.demoHelp, margin: 0 },
  mapSection: { display: 'flex', flexDirection: 'column', minWidth: 0, minHeight: 0, gap: 12 },
  mapSubtitle: { fontSize: 12, color: colors.demoDetail, marginLeft: 14 },
  select: {
    border: `1px solid ${colors.demoBorder}`,
    borderRadius: 8,
    padding: 6,
    background: colors.card,
    color: colors.demoControlText,
  },
  status: {
    display: 'flex',
    alignItems: 'center',
    gap: 9,
    background: colors.card,
    padding: '12px 16px',
    borderRadius: 12,
    fontSize: 14,
  },
  dot: { width: 9, height: 9, borderRadius: 9, flexShrink: 0 },
  phaseDetail: {
    color: colors.demoDetail,
    fontSize: 11,
    overflow: 'hidden',
    whiteSpace: 'nowrap',
    textOverflow: 'ellipsis',
  },
  warning: {
    padding: 10,
    background: colors.demoWarningBg,
    color: colors.demoWarningText,
    borderRadius: 8,
    fontSize: 12,
  },
  map: {
    flex: 1,
    minHeight: 280,
    borderRadius: 18,
    border: `1px solid ${colors.demoMapBorder}`,
    overflow: 'hidden',
    display: 'flex',
    position: 'relative',
    background: colors.demoMap,
  },
  empty: {
    flex: 1,
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'center',
    textAlign: 'center',
    color: colors.demoEmpty,
    fontSize: 14,
    padding: 30,
  },
  stale: {
    position: 'absolute',
    bottom: 12,
    left: 12,
    right: 12,
    textAlign: 'center',
    fontSize: 11,
    padding: 8,
    borderRadius: 8,
    background: colors.demoOverlay,
    color: colors.demoStale,
    pointerEvents: 'none',
  },
  cards: { display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 10 },
  card: {
    display: 'flex',
    flexDirection: 'column',
    gap: 6,
    background: colors.card,
    borderRadius: 12,
    padding: '14px 16px',
  },
  metricLabel: { fontSize: 12, color: colors.demoMetricLabel },
  metricValue: { fontSize: 23, letterSpacing: -0.5, color: colors.demoMetricValue },
  metricNote: { fontSize: 10, lineHeight: 1.5, color: colors.demoMetricNote },
  footer: {
    display: 'flex',
    justifyContent: 'space-between',
    flexWrap: 'wrap',
    gap: 6,
    fontSize: 10,
    color: colors.demoFooter,
    lineHeight: 1.7,
  },
};
