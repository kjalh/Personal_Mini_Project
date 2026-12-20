/** 로그인 세션이 유지되는 동안만 기기를 등록해요. 앱 종료 시에는 등록을 유지해요. */
export async function registerDevicePush(deps: {
  supported: boolean;
  projectId?: string;
  prepareChannel: () => Promise<unknown>;
  permission: () => Promise<boolean>;
  token: (projectId: string) => Promise<string>;
  active: () => boolean;
  save: (token: string) => Promise<void>;
}) {
  if (!deps.supported || !deps.projectId) return;
  await deps.prepareChannel();
  if (!(await deps.permission()) || !deps.active()) return;
  const token = await deps.token(deps.projectId);
  if (deps.active()) await deps.save(token);
}

/** Android는 토큰 조회 완료도 변경 이벤트로 보내므로 진행 중 재진입을 막아요. */
export function createPushRefresh(
  getSession: () => string | null,
  setup: () => Promise<void>,
  onError: (error: unknown) => void,
) {
  let busy = false;
  return async function refresh(): Promise<void> {
    if (busy) return;
    busy = true;
    const session = getSession();
    try {
      await setup();
    } catch (error) {
      onError(error);
    } finally {
      busy = false;
      if (getSession() !== session) void refresh();
    }
  };
}
