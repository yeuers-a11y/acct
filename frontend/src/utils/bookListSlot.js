/**
 * 顶栏账套下拉的选项。
 *
 * **为什么还要补当前这一本**。顶栏那个下拉显示的是「当前正在看的账套」
 * 名字，而 ``store.books`` 是列表接口给的那一份 —— 两者偶尔会不一致（列表还没刷新、
 * 当前账套是刚切过去的）。不补的话 el-select 会把当前值显示成**裸 id**。
 *
 * **只补当前这一本**，不把整批塞进去：列表接口给什么就显示什么。
 */
export function bookSelectOptions(books, currentBook) {
  const rows = Array.isArray(books) ? books : []
  if (!currentBook || rows.some((b) => b.id === currentBook.id)) return rows
  return [currentBook, ...rows]
}
