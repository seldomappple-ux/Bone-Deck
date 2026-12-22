import type { Mode } from '../engine/intent'

type Preferences = { auto_fill: boolean; gesture: Mode; hide_empty_groups: boolean }
let localKey = ''
export const preferences: Preferences = { auto_fill: true, gesture: 'B', hide_empty_groups: true }
const legacyKey = 'bone-c2-hide-empty-groups'
let legacy = false
let saving = false
// View preference only. Never send it with catalog or drag settings.
export let keepSortedGroups = true
const sortedKey = () => 'bone-c2-keep-sorted-groups' + (AtlasBridge.demo ? '-demo' : '')
export function loadPreferences(value?: Preferences | null) {
  try { keepSortedGroups = localStorage.getItem(sortedKey()) !== 'false' } catch {}
  if (value) {
    Object.assign(preferences, value)
    legacy = typeof value.hide_empty_groups !== 'boolean'
    if (legacy)
      try {
        preferences.hide_empty_groups = localStorage.getItem(legacyKey) !== 'false'
      } catch {}
  } else if (AtlasBridge.demo || value === null) {
    localKey = AtlasBridge.demo ? 'bone-c2-demo-preferences' : 'bone-c2-local-preferences'
    try {
      const local = JSON.parse(localStorage.getItem(localKey) || 'null')
      if (local?.gesture === 'B' || local?.gesture === 'C') preferences.gesture = local.gesture
      if (typeof local?.auto_fill === 'boolean') preferences.auto_fill = local.auto_fill
      if (typeof local?.hide_empty_groups === 'boolean')
        preferences.hide_empty_groups = local.hide_empty_groups
    } catch {}
  }
}
function sync() {
  for (const el of document.querySelectorAll<HTMLButtonElement>('[data-pref]')) {
    const selected =
      el.dataset.pref === 'groups' ? keepSortedGroups : el.dataset.pref === 'fill'
        ? preferences.auto_fill
        : el.dataset.pref === 'empty'
          ? preferences.hide_empty_groups
          : el.dataset.pref === preferences.gesture
    el.setAttribute('aria-pressed', String(selected))
    el.disabled = saving
  }
}
export function editor() {
  return `<section class="desktop-options">
    ${localKey ? '<small>桌面偏好仅保存在此浏览器</small>' : ''}
    <div><div><h3>自动补位</h3><p>合并或缩小磁贴后，后面的磁贴依次前移。保留手动留白。</p></div>
    <button type="button" aria-label="自动补位" data-pref="fill" aria-pressed="${preferences.auto_fill}"><i></i></button></div>
    <div><div><h3>移空后隐藏集群</h3><p>移出最后一张磁贴后，从当前桌面隐藏集群，保留笔记和状态。关闭后保留空集群。${legacy ? '此项仅保存在此浏览器。' : ''}</p></div>
    <button type="button" aria-label="移空后隐藏集群" data-pref="empty" aria-pressed="${preferences.hide_empty_groups}"><i></i></button></div>
    <div><div><h3>排序时保留集群</h3><p>按最近更新排序时，集群跟随最新活动的成员。关闭后平铺当前 Tab 的项目。仅在此浏览器生效。</p></div>
    <button type="button" aria-label="排序时保留集群" data-pref="groups" aria-pressed="${keepSortedGroups}"><i></i></button></div>
    <div><div><h3>拖放手势</h3><p>中心吸附会稳住目标，停留回弹会先让位再回来。</p></div>
    <div class="layout-side"><button type="button" data-pref="B" aria-pressed="${preferences.gesture === 'B'}">中心吸附</button><button type="button" data-pref="C" aria-pressed="${preferences.gesture === 'C'}">停留回弹</button></div></div>
  </section>`
}
document.addEventListener('click', async (e) => {
  const option = (e.target as Element).closest<HTMLElement>('[data-pref]')?.dataset.pref
  if (!option || saving) return
  if (option === 'groups') {
    try { localStorage.setItem(sortedKey(), String(!keepSortedGroups)) }
    catch { notify('桌面设置未保存'); return }
    keepSortedGroups = !keepSortedGroups
    sync()
    renderDesk()
    return
  }
  const next = { ...preferences }
  if (option === 'fill') next.auto_fill = !next.auto_fill
  else if (option === 'empty') next.hide_empty_groups = !next.hide_empty_groups
  else if (option === 'B' || option === 'C') next.gesture = option
  else return
  saving = true
  sync()
  try {
    if (localKey) localStorage.setItem(localKey, JSON.stringify(next))
    else if (legacy) {
      if (option === 'empty') localStorage.setItem(legacyKey, String(next.hide_empty_groups))
      else await AtlasBridge.saveDesktop({ gesture: next.gesture, auto_fill: next.auto_fill })
    } else await AtlasBridge.saveDesktop(next)
    Object.assign(preferences, next)
  } catch (error) {
    notify('桌面设置未保存 · ' + String(error))
  } finally {
    saving = false
    sync()
  }
})
