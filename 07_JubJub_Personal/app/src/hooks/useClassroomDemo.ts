import { useIsFocused } from '@react-navigation/native';
import { useCallback, useEffect, useRef, useState } from 'react';
import { AppState } from 'react-native';

import { getClassroomPark, getClassroomRoute, pollClassroomRobots } from '@/api/classroomDemo';
import { ApiError, request } from '@/api/client';
import type { Detection } from '@/api/robotProtocol';
import type { AssignedRobot, ManagedPark, RouteConfig } from '@/api/types';

function useManualRefresh() {
  const [key, setKey] = useState(0);
  const waiters = useRef<(() => void)[]>([]);
  const take = useCallback(() => {
    const pending = waiters.current.splice(0);
    return () => pending.splice(0).forEach((done) => done());
  }, []);
  const refresh = useCallback(
    () =>
      new Promise<void>((done) => {
        waiters.current.push(done);
        setKey((value) => value + 1);
      }),
    [],
  );
  useEffect(() => () => waiters.current.splice(0).forEach((done) => done()), []);
  return { key, refresh, take };
}

function useVisible() {
  const focused = useIsFocused();
  const [foreground, setForeground] = useState(AppState.currentState !== 'background');
  useEffect(() => {
    const subscription = AppState.addEventListener('change', (state) => setForeground(state === 'active'));
    return () => subscription.remove();
  }, []);
  return focused && foreground;
}

/** 기존 탐지 API의 위경도를 그대로 도면에 표시해요. */
export function useClassroomDetections(robotId: string | undefined) {
  const visible = useVisible();
  const { key, refresh, take } = useManualRefresh();
  const [result, setResult] = useState<{ robotId: string; items: Detection[] }>();
  useEffect(() => {
    const finish = take();
    if (!visible || !robotId) {
      finish();
      return;
    }
    let alive = true;
    let busy = false;
    let controller: AbortController;
    const load = async () => {
      if (busy) return;
      busy = true;
      controller = new AbortController();
      const deadline = setTimeout(() => controller.abort(), 5000);
      try {
        const items = await request<Detection[]>(`/robots/${encodeURIComponent(robotId)}/detections?limit=100`, {
          signal: controller.signal,
        });
        if (alive) setResult({ robotId, items });
      } catch {
        if (alive) setResult(undefined);
      } finally {
        clearTimeout(deadline);
        busy = false;
        finish();
      }
    };
    void load();
    const timer = setInterval(() => void load(), 5000);
    return () => {
      alive = false;
      controller?.abort();
      clearInterval(timer);
      finish();
    };
  }, [robotId, visible, key, take]);
  return {
    refresh,
    detections:
      result?.robotId === robotId
        ? (result?.items ?? []).map((item) => ({ id: item.id, position: { latitude: item.lat, longitude: item.lng } }))
        : [],
  };
}

/** 판별 실패 시에도 일반 지도는 기존 화면을 계속 사용해요. */
export function useClassroomDemoPark() {
  const visible = useVisible();
  const [park, setPark] = useState<ManagedPark | null>(null);
  useEffect(() => {
    if (!visible) return;
    let alive = true;
    let busy = false;
    let controller: AbortController;
    const load = async () => {
      if (busy) return;
      busy = true;
      controller = new AbortController();
      const deadline = setTimeout(() => controller.abort(), 5000);
      try {
        const value = await getClassroomPark(controller.signal);
        if (alive) setPark(value);
      } catch {
        if (alive) setPark(null);
      } finally {
        busy = false;
        clearTimeout(deadline);
      }
    };
    void load();
    const timer = setInterval(() => void load(), 15000);
    return () => {
      alive = false;
      controller?.abort();
      clearInterval(timer);
    };
  }, [visible]);
  return park;
}

export function useClassroomRobots(park: ManagedPark) {
  const visible = useVisible();
  const { key, refresh, take } = useManualRefresh();
  const [robots, setRobots] = useState<AssignedRobot[]>([]);
  const [error, setError] = useState<Error>();
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const finish = take();
    if (!visible) {
      finish();
      return;
    }
    const stop = pollClassroomRobots(
      park,
      (value) => {
        setRobots(value);
        setError(undefined);
        finish();
      },
      (e) => {
        setError(e);
        if (e instanceof ApiError && [401, 403, 409].includes(e.status)) setRobots([]);
        finish();
      },
    );
    const clock = setInterval(() => setNow(Date.now()), 500);
    return () => {
      stop();
      clearInterval(clock);
      finish();
    };
  }, [park, visible, key, take]);
  return { robots, error, now, refresh };
}

export function useClassroomRoute(park: ManagedPark, robotId: string | undefined) {
  const visible = useVisible();
  const { key, refresh, take } = useManualRefresh();
  const [result, setResult] = useState<{ robotId: string; route: RouteConfig }>();
  const [error, setError] = useState<Error>();
  useEffect(() => {
    const finish = take();
    if (!visible || !robotId) {
      finish();
      return;
    }
    let alive = true;
    let controller: AbortController;
    let busy = false;
    const load = async () => {
      if (busy) return;
      busy = true;
      controller = new AbortController();
      const deadline = setTimeout(() => controller.abort(), 5000);
      try {
        const route = await getClassroomRoute(park, robotId, controller.signal);
        if (alive) {
          setResult({ robotId, route });
          setError(undefined);
        }
      } catch (e) {
        if (alive) {
          setResult(undefined);
          setError(e instanceof Error ? e : new Error('순찰 설정을 불러오지 못했어요.'));
        }
      } finally {
        busy = false;
        clearTimeout(deadline);
        finish();
      }
    };
    void load();
    const timer = setInterval(() => void load(), 5000);
    return () => {
      alive = false;
      controller?.abort();
      clearInterval(timer);
      finish();
    };
  }, [park, robotId, visible, key, take]);
  return { route: result && result.robotId === robotId ? result.route : undefined, error, refresh };
}
