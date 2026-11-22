/**
 * 「拓展功能的授权变了」的自定义事件名。
 *
 * **为什么需要它**：侧栏里那两项的显隐由 MainLayout 在挂载时问一次
 * ``/sharedcard/access``、``/periodic/access`` 决定，而授权是在「用户与授权」
 * 页里改的 —— 不发这个信号，管理员给自己勾上之后侧栏要到整页刷新才出现
 * 「拓展功能」，看起来像没保存；收回时反过来，菜单项还在、点进去全 404。
 *
 * 与 ``FOREGROUND_REFRESH_EVENT`` 同一个写法：窗口级事件，不改 store 的职责。
 */
export const GRANTS_CHANGED_EVENT = 'cwq:grants-changed'

export function notifyGrantsChanged() {
  window.dispatchEvent(new CustomEvent(GRANTS_CHANGED_EVENT))
}
