import type { RobotTask } from '@/api/robotProtocol';

/** Preserve the last attempted patrol after the server clears currentTaskId. Missed schedules never ran. */
export function selectDemoTask(currentTaskId: string | null, recentTasks: RobotTask[]) {
  if (currentTaskId) return { id: currentTaskId, current: true };
  const previous = recentTasks.find((task) => task.taskType === 'patrol' && task.result !== 'missed');
  return previous ? { id: previous.id, current: false } : null;
}
