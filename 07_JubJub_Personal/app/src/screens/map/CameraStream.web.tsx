import { createElement } from 'react';

import type { CameraStreamProps } from './CameraStream';

export function CameraStream({ url, onError }: CameraStreamProps) {
  return createElement('img', {
    src: url,
    alt: '로봇 실시간 영상',
    onError,
    style: { width: '100%', height: '100%', objectFit: 'contain' },
  });
}
