import { useState } from 'react';
import { RefreshControl } from 'react-native';

import { colors } from '@/theme';

/**
 * 화면을 아래로 당기면 로딩 아이콘을 띄우고 다시 불러와요.
 * 돌려받은 값을 ScrollView의 refreshControl에 그대로 넣어요.
 * @param refresh 다 불러올 때까지 기다리는 함수. 예) () => Promise.all([refreshA(), refreshB()])
 */
export function usePullRefresh(refresh: () => Promise<unknown>) {
  const [refreshing, setRefreshing] = useState(false);
  const onRefresh = async () => {
    setRefreshing(true);
    try {
      await refresh();
    } finally {
      setRefreshing(false);
    }
  };
  return (
    <RefreshControl refreshing={refreshing} onRefresh={onRefresh} tintColor={colors.brand} colors={[colors.brand]} />
  );
}
