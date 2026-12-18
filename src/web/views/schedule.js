/*
 * 日程 (``#/schedule``) —— 用户自己登记课堂 / 自学时间块。
 *
 * 与「今日」页的区别: 今日页回答“今天有什么课 / 哪些材料没处理”(**事实**);
 * 日程页回答“我打算什么时候学什么”(**计划**)。一条日程由用户 (或经确认的
 * 助手) 写下来, 到点后可以标记完成 —— 它不依赖任何证据链。
 *
 * 数据口径:
 *   - 一条日程必须挂在一门课程上 (全项目的数据都以课程为作用域);
 *   - 视图 = 苹果日历式三视图 (月 / 周 / 日), 默认月视图;
 *   - 课程课堂 (sessions) 作为只读叠层画进日历 (来自 /api/sessions, 失败静默);
 *   - 日期区间只是**浏览窗口**, 不是数据的生命周期 —— 换窗口只是重取一次。
 */
'use strict';

/** 正在编辑的日程 ID (null = 新增)。只活在内存里:
 *  编辑不是一种跨会话偏好, 刷新后回到“新增”最可预期。 */
let scheduleRequest = 0;
let scheduleDate = '';
let scheduleWeek = true;
let scheduleHighlight = '';
let __scheduleEditingId = null;
/** 日历视图: 'month' | 'week' | 'day' (默认月视图)。 */
let scheduleView = 'month';
/** 日视图右侧迷你月历当前翻看的月份 YYYY-MM; 为空时跟随锚点日期。 */
let scheduleMiniMonth = '';

// ---------------------------------------------------------------- 日期工具

function schedulePad(n) {
  return String(n).length < 2 ? '0' + n : String(n);
}

/** 本机日历日 (``YYYY-MM-DD``)。与后端 ``schedule_today()`` 同一口径:
 *  这是“用户今天看到的日期”, 不是 UTC 日期。 */
function scheduleLocalDate(offsetDays) {
  const now = new Date();
  now.setDate(now.getDate() + Number(offsetDays || 0));
  return now.getFullYear() + '-' + schedulePad(now.getMonth() + 1) +
    '-' + schedulePad(now.getDate());
}

/** ``YYYY-MM-DD`` → { y, m, d } (非法返回 null)。全部按本地年月日构造。 */
function scheduleParseIso(iso) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(iso || ''));
  if (!m) return null;
  const y = Number(m[1]);
  const mo = Number(m[2]);
  const d = Number(m[3]);
  if (mo < 1 || mo > 12 || d < 1 || d > 31) return null;
  const probe = new Date(y, mo - 1, d);
  if (probe.getFullYear() !== y || probe.getMonth() !== mo - 1 || probe.getDate() !== d) return null;
  return { y: y, m: mo, d: d };
}

/** Date → ``YYYY-MM-DD`` (本地时区, 不走 toISOString 的 UTC)。 */
function scheduleFormatIso(dateObj) {
  if (!dateObj || typeof dateObj.getFullYear !== 'function') return '';
  return dateObj.getFullYear() + '-' + schedulePad(dateObj.getMonth() + 1) +
    '-' + schedulePad(dateObj.getDate());
}

function scheduleDayNumber(iso) {
  const p = scheduleParseIso(iso);
  if (!p) return NaN;
  return Math.round(Date.UTC(p.y, p.m - 1, p.d) / 86400000);
}

/** 该日所在周的**周一** (周一 = 第 1 列, 周日 = 第 7 列)。 */
function scheduleStartOfWeek(iso) {
  const p = scheduleParseIso(iso);
  if (!p) return iso;
  const d = new Date(p.y, p.m - 1, p.d);
  const back = (d.getDay() + 6) % 7;
  d.setDate(d.getDate() - back);
  return scheduleFormatIso(d);
}

/** 1..7 (周一=1 .. 周日=7)。 */
function scheduleWeekdayIndex(iso) {
  const p = scheduleParseIso(iso);
  if (!p) return 1;
  const dow = new Date(p.y, p.m - 1, p.d).getDay();
  return dow === 0 ? 7 : dow;
}

/** 月网格: 从本月 1 号所在周的周一到月末所在周的周日, 共 35 或 42 天。 */
function scheduleMonthGridRange(iso) {
  const p = scheduleParseIso(iso) || scheduleParseIso(scheduleLocalDate(0));
  const firstDay = scheduleFormatIso(new Date(p.y, p.m - 1, 1));
  const lastDay = scheduleFormatIso(new Date(p.y, p.m, 0));
  const gridStart = scheduleStartOfWeek(firstDay);
  let gridEnd = scheduleAddDays(scheduleStartOfWeek(lastDay), 6);
  let total = scheduleDayNumber(gridEnd) - scheduleDayNumber(gridStart) + 1;
  if (!(total > 0)) total = 35;
  if (total < 35) {
    gridEnd = scheduleAddDays(gridStart, 34);
    total = 35;
  } else if (total > 35) {
    gridEnd = scheduleAddDays(gridStart, 41);
    total = 42;
  }
  const days = [];
  for (let i = 0; i < total; i += 1) days.push(scheduleAddDays(gridStart, i));
  return { firstDay: firstDay, lastDay: lastDay, gridStart: gridStart, gridEnd: gridEnd, days: days };
}

const SCHEDULE_MONTHS = {
  es: ['enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio',
    'julio', 'agosto', 'septiembre', 'octubre', 'noviembre', 'diciembre'],
  ca: ['gener', 'febrer', 'març', 'abril', 'maig', 'juny',
    'juliol', 'agost', 'setembre', 'octubre', 'novembre', 'desembre'],
};

/** 年月标题: zh 用 ``YYYY 年 M 月``; es/ca 用自带的月份名数组 (不依赖 locale)。 */
function scheduleMonthHeading(iso) {
  const p = scheduleParseIso(iso) || scheduleParseIso(scheduleLocalDate(0));
  if (state.lang === 'zh') return p.y + ' 年 ' + p.m + ' 月';
  const names = SCHEDULE_MONTHS[state.lang] || SCHEDULE_MONTHS.es;
  const name = names[p.m - 1] || '';
  return name + ' ' + p.y;
}

/** '09:30' → 570 分钟; 无效返回 null。 */
function scheduleParseClockMinutes(hhmm) {
  const m = /^(\d{1,2}):(\d{2})$/.exec(String(hhmm || '').trim());
  if (!m) return null;
  const h = Number(m[1]);
  const mi = Number(m[2]);
  if (h < 0 || h > 24 || mi < 0 || mi > 59) return null;
  return h * 60 + mi;
}

/** 从 parseSessionTitle(session.title).time (如 '15:00–17:00') 提取起止。 */
function scheduleParseSessionTimeRange(parsedTime) {
  const m = /(\d{1,2}:\d{2})\s*[–—-]\s*(\d{1,2}:\d{2})/.exec(String(parsedTime || ''));
  if (!m) return { start: '', end: '' };
  const padClock = (text) => {
    const parts = String(text || '').split(':');
    return schedulePad(Number(parts[0])) + ':' + (parts[1] || '00');
  };
  return { start: padClock(m[1]), end: padClock(m[2]) };
}

function scheduleKindLabel(kind) {
  return kind === 'class' ? t('schedule.kind.class') : t('schedule.kind.study');
}

function scheduleStatusLabel(status) {
  if (status === 'done') return t('schedule.status.done');
  if (status === 'cancelled') return t('schedule.status.cancelled');
  return t('schedule.status.planned');
}

function scheduleStatusPill(status) {
  const cls = status === 'done' ? 'pill-ok'
    : (status === 'cancelled' ? 'pill-muted' : 'pill-info');
  return '<span class="pill ' + cls + '">' + esc(scheduleStatusLabel(status)) + '</span>';
}

/** 一天的分组标题: 今天 / 明天优先, 其余用课表同款 ``09/22 · 周二``。
 *  标题是**派生显示**, 不改变任何数据 (日期本身照原样显示在 title 里)。 */
function scheduleDayLabel(date, today) {
  if (date === today) return t('schedule.today');
  const tomorrow = scheduleAddDays(today, 1);
  if (date === tomorrow) return t('schedule.tomorrow');
  return sessionDayLabel(date);
}

function scheduleAddDays(iso, days) {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(iso || ''));
  if (!match) return iso;
  const d = new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
  d.setDate(d.getDate() + Number(days));
  return d.getFullYear() + '-' + schedulePad(d.getMonth() + 1) +
    '-' + schedulePad(d.getDate());
}

/** 批量创建上限: 防止误操作一次生成成百上千条日程。 */
const SCHEDULE_BATCH_MAX = 90;

/** 返回 1 (周一) ~ 7 (周日); 解析失败返回 0。按本地日历日计算。 */
function scheduleIsoWeekday(iso) {
  const p = scheduleParseIso(iso);
  if (!p) return 0;
  const dow = new Date(p.y, p.m - 1, p.d).getDay();
  return dow === 0 ? 7 : dow;
}

/** 按重复规则展开日期 (本地日历日, 绝不用 UTC 解析)。
 *  允许返回长度超过 SCHEDULE_BATCH_MAX, 由 UI 提示“当前为 N 条, 超过上限”。 */
function scheduleExpandDates(startIso, mode, untilIso, weekdays) {
  if (!startIso) return [];
  if (mode === 'none') return [startIso];
  if (!untilIso || untilIso < startIso) return [];
  if (mode === 'weekly' && (!weekdays || !weekdays.length)) return [];
  const out = [];
  let cur = startIso;
  let guard = 0;
  while (cur <= untilIso && guard < 400) {
    guard += 1;
    const wd = scheduleIsoWeekday(cur);
    if (mode === 'daily') out.push(cur);
    else if (mode === 'weekdays') { if (wd >= 1 && wd <= 5) out.push(cur); }
    else if (mode === 'weekends') { if (wd === 6 || wd === 7) out.push(cur); }
    else if (mode === 'weekly') { if (weekdays.indexOf(wd) >= 0) out.push(cur); }
    cur = scheduleAddDays(cur, 1);
  }
  return out;
}

/** 把已排序的条目按日期分组 (顺序保持入口顺序 —— 后端已确定性排序)。 */
function scheduleGroups(entries) {
  const groups = [];
  let current = null;
  (entries || []).forEach((entry) => {
    const date = String(entry.date || '');
    if (!current || current.date !== date) {
      current = { date: date, items: [] };
      groups.push(current);
    }
    current.items.push(entry);
  });
  return groups;
}

// ---------------------------------------------------------------- Sessions 叠层

/**
 * 并行拉取 ``__courseCache`` 内各课程的课堂列表 (只读 GET, 单课失败静默降级)。
 * 真实后端接口是 ``GET /api/sessions?course_id=<id>``, 返回 ``{ sessions: [...] }``,
 * 日期字段是 ``date`` (不是 session_date), 时间编码在 ``title`` 里由
 * ``parseSessionTitle`` 拆出。仅保留落在 [from, to] 内、日期合法的课堂。
 */
async function scheduleLoadSessions(courses, from, to) {
  const list = (courses || []).filter((course) => course && course.course_id);
  if (!list.length) return [];
  const results = await Promise.all(list.map((course) =>
    api('/sessions', { query: { course_id: course.course_id } })
      .then((data) => ({ course: course, sessions: (data && data.sessions) || [] }))
      .catch(() => ({ course: course, sessions: [] }))));
  const out = [];
  results.forEach((bucket) => {
    const course = bucket.course;
    (bucket.sessions || []).forEach((session) => {
      if (!session) return;
      const iso = String(session.date || session.session_date || '').slice(0, 10);
      if (!/^\d{4}-\d{2}-\d{2}$/.test(iso)) return;
      if (from && iso < from) return;
      if (to && iso > to) return;
      const parsed = parseSessionTitle(session.title);
      const range = scheduleParseSessionTimeRange(parsed.time);
      out.push({
        kind: 'session',
        session_id: session.session_id,
        course_id: course.course_id,
        course_name: course.name || course.code || '',
        date: iso,
        start: range.start,
        end: range.end,
        title: parsed.kind || parsed.head || session.title || '',
        who: [parsed.mid, parsed.room].filter(Boolean).join(' · '),
        href: '#/courses/' + encodeURIComponent(course.course_id) +
          '/sessions/' + encodeURIComponent(session.session_id),
      });
    });
  });
  return out;
}

// ---------------------------------------------------------------- 渲染

function scheduleCounts(entries, today) {
  const weekEnd = scheduleAddDays(today, 6);
  let todayCount = 0;
  let weekCount = 0;
  let planned = 0;
  let done = 0;
  (entries || []).forEach((entry) => {
    if (entry.date === today) todayCount += 1;
    if (entry.date >= today && entry.date <= weekEnd) weekCount += 1;
    if (entry.status === 'done') done += 1;
    else if (entry.status !== 'cancelled') planned += 1;
  });
  return { today: todayCount, week: weekCount, planned: planned, done: done, total: (entries || []).length };
}

function scheduleMetric(label, value) {
  return '<div class="sched-metric"><span class="sched-metric-label">' + esc(label) +
    '</span><strong class="sched-metric-value">' + esc(value) + '</strong></div>';
}

function scheduleCourseOptions(selected) {
  return (__courseCache || []).map((course) =>
    '<option value="' + esc(course.course_id) + '"' +
    (course.course_id === selected ? ' selected' : '') + '>' +
    // 课程名永远存在 (create_course 要求非空); 万一旧数据缺名, 显示破折号
    // 也**绝不**回落到 course_id —— 那是内部标识, 对用户零信息量。
    esc(course.name || course.code || '—') + '</option>').join('');
}

/** 新建 / 编辑表单。编辑时把原值填回去, 并用 data-entry-id 表明这是修改;
 *  提交按钮文案随之变化 —— “添加”和“保存修改”是两种不同承诺。
 *  关闭态由 CSS 隐藏 (仅用顶栏唯一的「+ 新增日程」按钮唤起)。 */
function scheduleForm(entries, today) {
  const editing = __scheduleEditingId
    ? (entries || []).filter((e) => e.entry_id === __scheduleEditingId)[0]
    : null;
  const courseId = (editing && editing.course_id) || state.courseId ||
    ((__courseCache[0] || {}).course_id || '');
  const value = (key, fallback) => esc((editing && editing[key]) || fallback || '');
  const repeatModes = [
    ['none', 'schedule.repeat.none'],
    ['daily', 'schedule.repeat.daily'],
    ['weekdays', 'schedule.repeat.weekdays'],
    ['weekends', 'schedule.repeat.weekends'],
    ['weekly', 'schedule.repeat.weekly'],
  ];
  const repeatButtons = repeatModes.map((entry, index) =>
    '<button type="button" class="sched-repeat-btn' + (index === 0 ? ' active' : '') + '"' +
      ' data-repeat="' + entry[0] + '" aria-pressed="' + (index === 0 ? 'true' : 'false') + '">' +
      esc(t(entry[1])) + '</button>').join('');
  const wdButtons = [1, 2, 3, 4, 5, 6, 7].map((wd) =>
    '<button type="button" class="sched-wd-btn" data-repeat-wd="' + wd + '"' +
      ' aria-pressed="false">' + esc(t('schedule.wd.' + wd)) + '</button>').join('');
  const spanButtons = [[7, 'schedule.repeat.range1w'], [14, 'schedule.repeat.range2w'],
    [28, 'schedule.repeat.range4w'], [56, 'schedule.repeat.range8w']].map((entry) =>
    '<button type="button" class="sched-span-btn" data-repeat-span="' + entry[0] + '">' +
      esc(t(entry[1])) + '</button>').join('');
  const repeatBlock = editing ? '' :
    '<div class="sched-repeat">' +
      '<span class="sched-repeat-title">' + esc(t('schedule.repeat.label')) + '</span>' +
      '<input type="hidden" name="repeat" value="none">' +
      '<div class="sched-repeat-modes" role="group" aria-label="' + esc(t('schedule.repeat.label')) + '">' +
        repeatButtons +
      '</div>' +
      '<div id="sched-repeat-extra" class="sched-repeat-extra" hidden>' +
        '<div id="sched-repeat-weekdays" class="sched-repeat-weekdays" hidden>' +
          '<span class="sched-repeat-title">' + esc(t('schedule.repeat.days')) + '</span>' +
          wdButtons +
        '</div>' +
        '<div class="sched-repeat-range">' +
          '<label class="field"><span>' + esc(t('schedule.repeat.until')) + '</span>' +
            '<input type="date" name="repeat_until" value="' + esc(scheduleAddDays(today, 27)) + '"></label>' +
          '<div class="sched-repeat-spans">' + spanButtons + '</div>' +
        '</div>' +
        '<p id="sched-repeat-preview" class="sched-repeat-preview"></p>' +
      '</div>' +
    '</div>';
  return '<details id="sched-editor" class="card sched-form-card"' + (editing ? ' open' : '') + '>' +
    '<summary class="sched-editor-summary">＋ ' + esc(editing ? t('schedule.editTitle') : t('schedule.addTitle')) + '</summary>' +
    '<div class="sched-editor-head">' +
      '<h3>' + esc(editing ? t('schedule.editTitle') : t('schedule.addTitle')) + '</h3>' +
      '<button type="button" class="sched-editor-close" data-sched-close="1"' +
        ' aria-label="' + esc(t('schedule.closeForm')) + '" title="' + esc(t('schedule.closeForm')) + '">×</button>' +
    '</div>' +
    '<p class="tiny muted">' + esc(t('schedule.formHint')) + '</p>' +
    '<form id="schedule-form" class="sched-form" data-entry-id="' +
      esc(editing ? editing.entry_id : '') + '">' +
    '<div class="sched-form-grid">' +
    '<label class="field"><span>' + esc(t('schedule.field.title')) + '</span>' +
      '<input name="title" required maxlength="200" autocomplete="off" value="' + value('title') + '"></label>' +
    '<label class="field"><span>' + esc(t('schedule.field.kind')) + '</span>' +
      '<select name="kind">' +
      '<option value="study"' + ((!editing || editing.kind === 'study') ? ' selected' : '') + '>' +
        esc(t('schedule.kind.study')) + '</option>' +
      '<option value="class"' + ((editing && editing.kind === 'class') ? ' selected' : '') + '>' +
        esc(t('schedule.kind.class')) + '</option>' +
      '</select></label>' +
    '<label class="field"><span>' + esc(t('schedule.field.course')) + '</span>' +
      '<select name="course_id">' + scheduleCourseOptions(courseId) + '</select></label>' +
    '<label class="field"><span>' + esc(t('schedule.field.date')) + '</span>' +
      '<input type="date" name="date" required value="' + value('date', today) + '"></label>' +
    '<label class="field"><span>' + esc(t('schedule.field.start')) + '</span>' +
      '<input type="time" name="start" value="' + value('start') + '"></label>' +
    '<label class="field"><span>' + esc(t('schedule.field.end')) + '</span>' +
      '<input type="time" name="end" value="' + value('end') + '"></label>' +
    '</div>' +
    '<details' + (editing && editing.notes ? ' open' : '') + '><summary>' + esc(t('schedule.field.notes')) + '</summary><label class="field"><span>' + esc(t('schedule.field.notes')) + '</span>' +
      '<textarea name="notes" rows="2" maxlength="2000">' + value('notes') + '</textarea></label></details>' +
    repeatBlock +
    '<div class="sched-form-actions">' +
      '<button type="submit" class="primary">' +
        esc(editing ? t('schedule.save') : t('schedule.create')) + '</button>' +
      (editing
        ? '<button type="button" class="small" data-action="schedule-cancel">' +
          esc(t('schedule.cancelEdit')) + '</button>'
        : '<button type="button" class="small" data-sched-close="1">' +
          esc(t('schedule.cancelAdd')) + '</button>') +
    '</div></form></details>';
}

function scheduleItem(entry, today) {
  const time = entry.start
    ? '<strong>' + esc(entry.start) + '</strong>' +
      (entry.end ? '<span class="sched-time-sep">–' + esc(entry.end) + '</span>' : '')
    : '<strong class="muted">' + esc(t('schedule.noTime')) + '</strong>';
  const duration = entry.duration_minutes
    ? '<span class="sched-duration">' + esc(t('schedule.minutes', { n: entry.duration_minutes })) + '</span>'
    : '';
  const course = '<span class="pill pill-muted">' + esc(courseLabel(entry.course_id)) + '</span>';
  const assistant = entry.source === 'assistant'
    ? '<span class="pill pill-info">' + esc(t('schedule.fromAssistant')) + '</span>'
    : '';
  // 逾期 = 计划时间已经过去, 但仍未完成 (不是错误, 只是“需要你决定”).
  const overdue = entry.status === 'planned' && entry.date < today;
  const toggleLabel = entry.status === 'done'
    ? t('schedule.reopen') : t('schedule.complete');
  const toggleStatus = entry.status === 'done' ? 'planned' : 'done';
  return '<article id="sched-' + esc(entry.entry_id) + '" class="sched-item' + (entry.entry_id === scheduleHighlight ? ' sched-highlight' : '') + '" data-status="' + esc(entry.status) + '"' +
    (overdue ? ' data-overdue="true"' : '') + '>' +
    '<div class="sched-time">' + time + duration + '</div>' +
    '<div class="sched-main">' +
      '<div class="sched-title">' + esc(entry.title) +
        ' <span class="pill ' + (entry.kind === 'class' ? 'pill-ok' : 'pill-info') + '">' +
          esc(scheduleKindLabel(entry.kind)) + '</span> ' + course + assistant + '</div>' +
      (entry.notes ? '<div class="sched-meta">' + esc(entry.notes) + '</div>' : '') +
      '<div class="sched-meta">' + scheduleStatusPill(entry.status) +
        (overdue ? ' <span class="pill pill-warn">' + esc(t('schedule.overdue')) + '</span>' : '') +
        ' <span class="tiny muted mono">' + esc(entry.entry_id) + '</span></div>' +
    '</div>' +
    '<div class="sched-actions">' +
      '<button type="button" class="small" data-action="schedule-toggle" ' +
        'data-entry="' + esc(entry.entry_id) + '" data-status="' + toggleStatus + '">' +
        esc(toggleLabel) + '</button>' +
      '<button type="button" class="small" data-action="schedule-edit" ' +
        'data-entry="' + esc(entry.entry_id) + '">' + esc(t('schedule.edit')) + '</button>' +
      '<button type="button" class="small danger" data-action="schedule-delete" ' +
        'data-entry="' + esc(entry.entry_id) + '">' + esc(t('schedule.delete')) + '</button>' +
    '</div></article>';
}

function scheduleDaySection(group, today) {
  const isToday = group.date === today;
  return '<section class="sched-day' + (isToday ? ' sched-day-today' : '') + '" data-date="' +
    esc(group.date) + '">' +
    '<header class="sched-day-head"><h2>' + esc(scheduleDayLabel(group.date, today)) + '</h2>' +
      '<span class="tiny muted">' + esc(group.date) + ' · ' +
      esc(t('schedule.itemCount', { n: group.items.length })) + '</span></header>' +
    group.items.map((entry) => scheduleItem(entry, today)).join('') +
    '</section>';
}

// ---------------------------------------------------------------- 日历 (月 / 周 / 日)

const SCHEDULE_GRID_START_MIN = 7 * 60;   // 07:00
const SCHEDULE_GRID_END_MIN = 24 * 60;    // 24:00
const SCHEDULE_HOUR_PX = 48;              // 每小时 48px → 17h = 816px

/** 把 entries 与 sessions 按日期合并, 并按 start 升序 (无时刻置顶)。 */
function scheduleMergeEvents(entries, sessions, today) {
  const map = {};
  const push = (iso, item) => {
    if (!iso) return;
    if (!map[iso]) map[iso] = [];
    map[iso].push(item);
  };
  (entries || []).forEach((entry) => {
    const iso = String(entry.date || '');
    if (!iso) return;
    push(iso, {
      kind: entry.kind === 'class' ? 'class' : 'study',
      entry_id: entry.entry_id,
      date: iso,
      start: String(entry.start || ''),
      end: String(entry.end || ''),
      title: entry.title || '',
      status: entry.status || 'planned',
      overdue: entry.status === 'planned' && iso < today,
      course_name: courseLabel(entry.course_id),
      notes: entry.notes || '',
    });
  });
  (sessions || []).forEach((session) => push(session.date, session));
  Object.keys(map).forEach((iso) => {
    map[iso].sort((a, b) => {
      const am = scheduleParseClockMinutes(a.start);
      const bm = scheduleParseClockMinutes(b.start);
      if (am === null && bm === null) return 0;
      if (am === null) return -1;
      if (bm === null) return 1;
      return am - bm;
    });
  });
  return map;
}

/** 月视图里的一天: 胶囊 (最多 3 条) + 溢出计数。 */
function scheduleChip(ev) {
  const time = ev.start
    ? '<span class="cal-chip-time">' + esc(ev.start) + '</span>'
    : '';
  const title = '<span class="cal-chip-title">' + esc(ev.title || '') + '</span>';
  if (ev.kind === 'session') {
    return '<a class="cal-chip" data-kind="session" href="' + esc(ev.href || '#/schedule') + '">' +
      time + title + '</a>';
  }
  return '<button type="button" class="cal-chip" data-kind="' +
    esc(ev.kind === 'class' ? 'class' : 'study') + '"' +
    ' data-status="' + esc(ev.status) + '"' +
    ' data-overdue="' + (ev.overdue ? 'true' : 'false') + '"' +
    ' data-cal-focus="' + esc(ev.entry_id) + '">' + time + title + '</button>';
}

function scheduleMonthHtml(anchor, today, eventsByDate) {
  const grid = scheduleMonthGridRange(anchor);
  const monthKey = grid.firstDay.slice(0, 7);
  const wds = [];
  for (let i = 1; i <= 7; i += 1) {
    wds.push('<div class="cal-wd">' + esc(t('schedule.wd.' + i)) + '</div>');
  }
  const cells = grid.days.map((iso) => {
    const events = eventsByDate[iso] || [];
    const classes = 'cal-cell' +
      (iso.slice(0, 7) === monthKey ? '' : ' is-outside') +
      (iso === today ? ' is-today' : '') +
      (iso === anchor ? ' is-selected' : '');
    const shown = events.slice(0, 3).map(scheduleChip).join('');
    const more = events.length > 3
      ? '<span class="cal-more">' + esc(t('schedule.moreCount', { n: events.length - 3 })) + '</span>'
      : '';
    return '<div class="' + classes + '" data-cal-date="' + esc(iso) + '">' +
      '<div class="cal-cell-head">' +
        '<span class="cal-day-num">' + esc(String(scheduleParseIso(iso).d)) + '</span>' +
        '<button type="button" class="cal-cell-add" data-cal-add="' + esc(iso) + '"' +
          ' aria-label="' + esc(t('schedule.addOnDay')) + '">＋</button>' +
      '</div>' +
      '<div class="cal-cell-chips">' + shown + more + '</div>' +
      '</div>';
  }).join('');
  return '<div class="cal-month">' +
    '<div class="cal-weekdays">' + wds.join('') + '</div>' +
    '<div class="cal-grid">' + cells + '</div>' +
    '</div>';
}

/** 同列重叠事件的简单水平分栏 (lane) + 顶部像素定位。 */
function scheduleLaneLayout(items) {
  const sorted = items.slice().sort((a, b) => (a.startMin - b.startMin) || (a.endMin - b.endMin));
  const lanes = [];
  const placed = sorted.map((item) => {
    let lane = 0;
    while (lane < lanes.length && lanes[lane] > item.startMin) lane += 1;
    if (lane === lanes.length) lanes.push(item.endMin);
    else lanes[lane] = item.endMin;
    return { item: item, lane: lane };
  });
  const total = Math.max(1, lanes.length);
  return placed.map((row) => {
    const start = Math.max(SCHEDULE_GRID_START_MIN, Math.min(SCHEDULE_GRID_END_MIN, row.item.startMin));
    const end = Math.max(SCHEDULE_GRID_START_MIN, Math.min(SCHEDULE_GRID_END_MIN, row.item.endMin));
    const top = ((start - SCHEDULE_GRID_START_MIN) / 60) * SCHEDULE_HOUR_PX;
    const height = Math.max(18, ((end - start) / 60) * SCHEDULE_HOUR_PX);
    return {
      ev: row.item.ev,
      top: top,
      height: height,
      leftPct: (row.lane / total) * 100,
      widthPct: 100 / total,
    };
  });
}

/** 时间块 (周 / 日视图共用)。detailed=true 时附课程名与备注 (日视图)。 */
function scheduleEventBlock(item, detailed) {
  const ev = item.ev;
  const kind = ev.kind === 'session' ? 'session' : (ev.kind === 'class' ? 'class' : 'study');
  const style = 'top:' + item.top.toFixed(1) + 'px;height:' + item.height.toFixed(1) +
    'px;left:' + item.leftPct.toFixed(1) + '%;width:' + item.widthPct.toFixed(1) + '%;';
  const time = ev.start
    ? '<span class="cal-event-time">' + esc(ev.start) +
      (ev.end ? '–' + esc(ev.end) : '') + '</span>'
    : '';
  const title = '<span class="cal-event-title">' + esc(ev.title || '') + '</span>';
  let sub = '';
  if (detailed) {
    if (ev.course_name) sub += '<span class="cal-event-sub">' + esc(ev.course_name) + '</span>';
    if (ev.notes) sub += '<span class="cal-event-sub">' + esc(ev.notes) + '</span>';
  }
  const inner = time + title + sub;
  if (kind === 'session') {
    return '<a class="cal-event" data-kind="session" href="' + esc(ev.href || '#/schedule') +
      '" style="' + style + '">' + inner + '</a>';
  }
  return '<button type="button" class="cal-event" data-kind="' + kind + '"' +
    ' data-status="' + esc(ev.status || 'planned') + '"' +
    (ev.overdue ? ' data-overdue="true"' : '') +
    ' data-cal-focus="' + esc(ev.entry_id || '') + '" style="' + style + '">' + inner + '</button>';
}

function scheduleTimelineColumn(iso, events, today, detailed) {
  const timed = [];
  (events || []).forEach((ev) => {
    const startMin = scheduleParseClockMinutes(ev.start);
    if (startMin === null) return;
    let endMin = scheduleParseClockMinutes(ev.end);
    if (endMin === null || endMin <= startMin) endMin = startMin + 60;
    timed.push({ ev: ev, startMin: startMin, endMin: endMin });
  });
  const laid = scheduleLaneLayout(timed);
  let html = laid.map((item) => scheduleEventBlock(item, detailed)).join('');
  // 实时时刻线: 只画在 serverToday 那一列, 且当前本地时间在 07:00–23:59。
  if (iso === today) {
    const now = new Date();
    const nowMin = now.getHours() * 60 + now.getMinutes();
    if (nowMin >= SCHEDULE_GRID_START_MIN && nowMin < SCHEDULE_GRID_END_MIN) {
      const top = ((nowMin - SCHEDULE_GRID_START_MIN) / 60) * SCHEDULE_HOUR_PX;
      html += '<div class="cal-now-line" style="top:' + top.toFixed(1) + 'px"></div>';
    }
  }
  return '<div class="cal-day-col" data-cal-date="' + esc(iso) + '">' + html + '</div>';
}

function scheduleHourLabels() {
  const out = [];
  for (let h = 7; h <= 23; h += 1) {
    out.push('<div class="cal-hour">' + schedulePad(h) + ':00</div>');
  }
  return out.join('');
}

function scheduleAlldayChips(events) {
  return (events || [])
    .filter((ev) => scheduleParseClockMinutes(ev.start) === null)
    .map(scheduleChip)
    .join('');
}

function scheduleWeekHtml(anchor, today, eventsByDate) {
  const weekStart = scheduleStartOfWeek(anchor);
  const days = [];
  for (let i = 0; i < 7; i += 1) days.push(scheduleAddDays(weekStart, i));
  const head = days.map((iso) =>
    '<div class="cal-week-day' + (iso === today ? ' is-today' : '') + '" data-cal-date="' + esc(iso) + '">' +
      '<span class="cal-wd">' + esc(t('schedule.wd.' + scheduleWeekdayIndex(iso))) + '</span>' +
      '<span class="cal-day-num">' + esc(String(scheduleParseIso(iso).d)) + '</span>' +
    '</div>').join('');
  const allday = days.map((iso) =>
    '<div class="cal-allday-cell">' + scheduleAlldayChips(eventsByDate[iso]) + '</div>').join('');
  const cols = days.map((iso) =>
    scheduleTimelineColumn(iso, eventsByDate[iso], today, false)).join('');
  return '<div class="cal-week">' +
    '<div class="cal-week-scroll">' +
      '<div class="cal-week-inner">' +
        '<div class="cal-week-head">' +
          '<div class="cal-week-gutter"></div>' + head +
        '</div>' +
        '<div class="cal-allday-row">' +
          '<div class="cal-allday-label">' + esc(t('schedule.allDay')) + '</div>' + allday +
        '</div>' +
        '<div class="cal-timegrid">' +
          '<div class="cal-hours">' + scheduleHourLabels() + '</div>' + cols +
        '</div>' +
      '</div>' +
    '</div>' +
  '</div>';
}

function scheduleMiniMonthHtml(anchor, eventsByDate, today) {
  const monthKey = /^\d{4}-\d{2}$/.test(scheduleMiniMonth)
    ? scheduleMiniMonth
    : String(anchor).slice(0, 7);
  const first = monthKey + '-01';
  const grid = scheduleMonthGridRange(first);
  const wds = [];
  for (let i = 1; i <= 7; i += 1) {
    wds.push('<div class="cal-wd">' + esc(t('schedule.wd.' + i)) + '</div>');
  }
  const cells = grid.days.map((iso) => {
    const events = eventsByDate[iso] || [];
    const cls = 'cal-mini-day' +
      (iso.slice(0, 7) === monthKey ? '' : ' is-outside') +
      (iso === today ? ' is-today' : '') +
      (iso === anchor ? ' is-selected' : '');
    return '<button type="button" class="' + cls + '" data-cal-mini-day="' + esc(iso) + '">' +
      esc(String(scheduleParseIso(iso).d)) +
      (events.length ? '<span class="cal-mini-dot"></span>' : '') +
      '</button>';
  }).join('');
  return '<div class="cal-mini">' +
    '<div class="cal-mini-head">' +
      '<button type="button" class="cal-mini-nav" data-cal-mini="prev" aria-label="' +
        esc(t('schedule.prev')) + '">‹</button>' +
      '<span class="cal-mini-title">' + esc(scheduleMonthHeading(first)) + '</span>' +
      '<button type="button" class="cal-mini-nav" data-cal-mini="next" aria-label="' +
        esc(t('schedule.next')) + '">›</button>' +
    '</div>' +
    '<div class="cal-weekdays cal-mini-weekdays">' + wds.join('') + '</div>' +
    '<div class="cal-mini-grid">' + cells + '</div>' +
    '</div>';
}

function scheduleDaySummaryHtml(anchor, eventsByDate) {
  const events = eventsByDate[anchor] || [];
  const rows = events.map((ev) => {
    const kindLabel = ev.kind === 'session'
      ? t('schedule.kind.session')
      : scheduleKindLabel(ev.kind);
    return '<li class="cal-agenda-item" data-kind="' + esc(ev.kind) + '">' +
      '<span class="cal-agenda-time">' + esc(ev.start || t('schedule.allDay')) + '</span>' +
      '<span class="cal-agenda-title">' + esc(ev.title || '') + '</span>' +
      '<span class="cal-agenda-kind">' + esc(kindLabel) + '</span>' +
      '</li>';
  }).join('');
  return '<div class="cal-day-summary">' +
    '<div class="cal-aside-title">' + esc(t('schedule.selectedDay')) + ' · ' + esc(anchor) + '</div>' +
    (events.length
      ? '<ul class="cal-agenda">' + rows + '</ul>'
      : '<p class="small muted">' + esc(t('schedule.empty')) + '</p>') +
    '</div>';
}

function scheduleDayHtml(anchor, today, eventsByDate) {
  const allday = '<div class="cal-allday-row cal-allday-single">' +
    '<div class="cal-allday-label">' + esc(t('schedule.allDay')) + '</div>' +
    '<div class="cal-allday-cell">' + scheduleAlldayChips(eventsByDate[anchor]) + '</div>' +
    '</div>';
  return '<div class="cal-day-layout">' +
    '<div class="cal-day-main">' + allday +
      '<div class="cal-timegrid cal-timegrid-day">' +
        '<div class="cal-hours">' + scheduleHourLabels() + '</div>' +
        scheduleTimelineColumn(anchor, eventsByDate[anchor], today, true) +
      '</div>' +
    '</div>' +
    '<div class="cal-day-aside">' +
      scheduleMiniMonthHtml(anchor, eventsByDate, today) +
      scheduleDaySummaryHtml(anchor, eventsByDate) +
    '</div>' +
    '</div>';
}

function scheduleLegendHtml() {
  const items = [
    ['class', 'schedule.kind.class'],
    ['study', 'schedule.kind.study'],
    ['session', 'schedule.kind.session'],
  ];
  return '<div class="cal-legend" role="group" aria-label="' + esc(t('schedule.legend.title')) + '">' +
    items.map((entry) =>
      '<span class="cal-legend-item" data-kind="' + entry[0] + '">' +
        '<i class="cal-dot"></i>' + esc(t(entry[1])) +
      '</span>').join('') +
    '</div>';
}

function scheduleCalBarHtml(view, anchor, heading) {
  const views = [['month', 'schedule.view.month'], ['week', 'schedule.view.week'], ['day', 'schedule.view.day']];
  const seg = views.map((entry) => {
    const active = entry[0] === view;
    return '<button type="button" class="cal-seg-btn' + (active ? ' active' : '') + '"' +
      ' data-cal-view="' + entry[0] + '" aria-pressed="' + (active ? 'true' : 'false') + '">' +
      esc(t(entry[1])) + '</button>';
  }).join('');
  return '<div class="cal-bar">' +
    '<div class="cal-bar-lead">' +
      '<h2 class="cal-heading">' + esc(heading) + '</h2>' +
      scheduleLegendHtml() +
    '</div>' +
    '<div class="cal-seg" role="group">' + seg + '</div>' +
    '<div class="cal-bar-tools">' +
      '<div class="cal-nav">' +
        '<button type="button" class="cal-nav-btn" data-cal-nav="prev" aria-label="' +
          esc(t('schedule.prev')) + '" title="' + esc(t('schedule.prev')) + '">‹</button>' +
        '<button type="button" class="cal-nav-btn cal-nav-today" data-action="schedule-today">' +
          esc(t('schedule.today')) + '</button>' +
        '<button type="button" class="cal-nav-btn" data-cal-nav="next" aria-label="' +
          esc(t('schedule.next')) + '" title="' + esc(t('schedule.next')) + '">›</button>' +
      '</div>' +
      '<input id="sched-date" class="cal-date-input" type="date" value="' + esc(anchor) + '">' +
      '<button type="button" class="primary" data-action="schedule-add">＋ ' +
        esc(t('schedule.addTitle')) + '</button>' +
    '</div>' +
  '</div>';
}

// ---------------------------------------------------------------- 页面

async function pageSchedule(listOnly = false) {
  const request = ++scheduleRequest;
  markActiveNav('#/schedule');
  // 助手跳入某一条具体日程: scheduleWeek=false + scheduleHighlight → 日视图。
  if (!scheduleWeek && scheduleHighlight) scheduleView = 'day';
  const today = scheduleLocalDate(0);
  const anchor = scheduleDate || today;
  const view = scheduleView === 'week' || scheduleView === 'day' ? scheduleView : 'month';
  const monthGrid = scheduleMonthGridRange(anchor);
  const weekStart = scheduleStartOfWeek(anchor);
  const weekEnd = scheduleAddDays(weekStart, 6);
  let from;
  let to;
  if (view === 'week') {
    from = weekStart < scheduleAddDays(today, -7) ? weekStart : scheduleAddDays(today, -7);
    to = weekEnd > scheduleAddDays(today, 6) ? weekEnd : scheduleAddDays(today, 6);
  } else if (view === 'day') {
    from = monthGrid.gridStart;
    to = monthGrid.gridEnd;
  } else {
    from = monthGrid.gridStart < scheduleAddDays(today, -7) ? monthGrid.gridStart : scheduleAddDays(today, -7);
    to = monthGrid.gridEnd > scheduleAddDays(today, 6) ? monthGrid.gridEnd : scheduleAddDays(today, 6);
  }
  const data = await api('/schedule', { query: { from: from, to: to } });
  if (request !== scheduleRequest) return;
  const entries = data.entries || [];
  const serverToday = data.today || today;

  if (!__courseCache.length) {
    setView('<div class="page-head"><h1>' + esc(t('schedule.title')) + '</h1>' +
      '<p class="subtitle">' + esc(t('schedule.subtitle')) + '</p></div>' +
      '<div class="card"><h2>' + esc(t('schedule.noCourse')) + '</h2>' +
      '<p class="small">' + esc(t('schedule.needCourse')) + ' ' +
      '<a href="#/courses">' + esc(t('nav.myCourses')) + '</a></p></div>');
    return;
  }

  const sessions = await scheduleLoadSessions(__courseCache, from, to);
  if (request !== scheduleRequest) return;

  const counts = scheduleCounts(entries, serverToday);
  const groups = scheduleGroups(entries);
  const displayed = scheduleDate || serverToday;
  const upcoming = groups.filter((g) => g.date >= displayed);
  const history = groups.filter((g) => g.date < displayed);
  if (!upcoming.some((g) => g.date === displayed)) upcoming.unshift({ date: displayed, items: [] });
  const renderDay = (g) => g.items.length ? scheduleDaySection(g, serverToday) :
    '<section class="sched-day' + (g.date === serverToday ? ' sched-day-today' : '') + '"><h2>' + esc(scheduleDayLabel(g.date, serverToday)) + '</h2>' +
    '<p class="empty">' + esc(t(g.date === serverToday ? 'schedule.emptyToday' : 'schedule.empty')) + '</p></section>';
  const list = upcoming.map(renderDay).join('') +
    (history.length ? '<details><summary>' + esc(t('schedule.history')) + '</summary>' +
      history.map(renderDay).join('') + '</details>' : '') +
    '<details class="sched-more"><summary>' + esc(t('schedule.overview')) + '</summary><div class="sched-summary">' +
    scheduleMetric(t('schedule.todayLabel'), counts.today) +
    scheduleMetric(t('schedule.weekLabel'), counts.week) +
    scheduleMetric(t('schedule.plannedLabel'), counts.planned) +
    scheduleMetric(t('schedule.doneLabel'), counts.done) +
    '</div></details>';
  if (listOnly) {
    const host = document.getElementById('sched-list');
    if (host) host.innerHTML = list;
    const picker = document.getElementById('sched-date');
    if (picker) picker.value = anchor;
    wireScheduleCalendar();
    return;
  }

  const eventsByDate = scheduleMergeEvents(entries, sessions, serverToday);
  const heading = view === 'week'
    ? t('schedule.range', { from: weekStart, to: weekEnd })
    : scheduleMonthHeading(anchor);
  const calendarHtml = view === 'week'
    ? scheduleWeekHtml(anchor, serverToday, eventsByDate)
    : (view === 'day'
      ? scheduleDayHtml(anchor, serverToday, eventsByDate)
      : scheduleMonthHtml(anchor, serverToday, eventsByDate));

  setView('<div class="page-head"><h1>' + esc(t('schedule.title')) + '</h1></div>' +
    '<div id="sched-cal" class="cal-root">' +
      scheduleCalBarHtml(view, anchor, heading) +
      scheduleForm(entries, anchor) +
      '<div class="cal-view">' + calendarHtml + '</div>' +
    '</div>' +
    '<h2 class="sched-list-title">' + esc(t('schedule.agendaTitle')) + '</h2>' +
    '<div id="sched-list">' + list + '</div>');
  const picker = document.getElementById('sched-date');
  if (picker && picker.addEventListener) picker.addEventListener('change', () => {
    if (picker.value) scheduleBrowse(picker.value, false);
  });
  const marked = document.getElementById('sched-' + scheduleHighlight);
  if (scheduleHighlight && marked && marked.scrollIntoView) marked.scrollIntoView({ block: 'center' });
  wireScheduleCalendar();
  wireScheduleForm();
}

// ---------------------------------------------------------------- 交互

function wireScheduleCalendar() {
  const host = document.getElementById('sched-cal');
  if (!host || typeof host.addEventListener !== 'function') return;
  if (host.__calWired) return;
  host.__calWired = true;
  host.addEventListener('click', (event) => {
    const target = event.target;
    if (!target || typeof target.closest !== 'function') return;
    if (target.closest('a[href]')) return;   // 课堂胶囊是链接, 让浏览器自己导航
    const viewBtn = target.closest('[data-cal-view]');
    if (viewBtn) { event.preventDefault(); scheduleSetView(viewBtn.getAttribute('data-cal-view')); return; }
    const navBtn = target.closest('[data-cal-nav]');
    if (navBtn) { event.preventDefault(); scheduleShiftPeriod(navBtn.getAttribute('data-cal-nav')); return; }
    const miniBtn = target.closest('[data-cal-mini]');
    if (miniBtn) { event.preventDefault(); scheduleShiftMiniMonth(miniBtn.getAttribute('data-cal-mini')); return; }
    const addBtn = target.closest('[data-cal-add]');
    if (addBtn) { event.preventDefault(); scheduleOpenFormOn(addBtn.getAttribute('data-cal-add')); return; }
    const focusBtn = target.closest('[data-cal-focus]');
    if (focusBtn) { scheduleFocusEntry(focusBtn.getAttribute('data-cal-focus')); return; }
    const miniDay = target.closest('[data-cal-mini-day]');
    if (miniDay) { event.preventDefault(); scheduleSelectDay(miniDay.getAttribute('data-cal-mini-day')); return; }
    const cell = target.closest('[data-cal-date]');
    if (cell) { event.preventDefault(); scheduleSelectDay(cell.getAttribute('data-cal-date')); return; }
  });
  host.addEventListener('dblclick', (event) => {
    const target = event.target;
    if (!target || typeof target.closest !== 'function') return;
    const cell = target.closest('[data-cal-date]');
    if (!cell) return;
    scheduleDate = cell.getAttribute('data-cal-date') || scheduleDate;
    scheduleView = 'day';
    scheduleWeek = false;
    scheduleHighlight = '';
    pageSchedule();
  });
}

function scheduleSetView(view) {
  if (['month', 'week', 'day'].indexOf(view) < 0) return;
  scheduleView = view;
  scheduleWeek = view === 'week';
  scheduleHighlight = '';
  return pageSchedule();
}

function scheduleShiftPeriod(dir) {
  const delta = dir === 'prev' ? -1 : 1;
  const anchor = scheduleDate || scheduleLocalDate(0);
  const p = scheduleParseIso(anchor) || scheduleParseIso(scheduleLocalDate(0));
  if (scheduleView === 'month') {
    const target = new Date(p.y, p.m - 1 + delta, 1);
    const lastDay = new Date(target.getFullYear(), target.getMonth() + 1, 0).getDate();
    const day = Math.min(p.d, lastDay);
    scheduleDate = scheduleFormatIso(new Date(target.getFullYear(), target.getMonth(), day));
  } else if (scheduleView === 'week') {
    scheduleDate = scheduleAddDays(anchor, delta * 7);
  } else {
    scheduleDate = scheduleAddDays(anchor, delta);
  }
  scheduleMiniMonth = '';
  scheduleHighlight = '';
  return pageSchedule();
}

function scheduleShiftMiniMonth(dir) {
  const anchor = scheduleDate || scheduleLocalDate(0);
  const monthKey = /^\d{4}-\d{2}$/.test(scheduleMiniMonth) ? scheduleMiniMonth : anchor.slice(0, 7);
  const p = scheduleParseIso(monthKey + '-01') || scheduleParseIso(scheduleLocalDate(0));
  const target = new Date(p.y, p.m - 1 + (dir === 'prev' ? -1 : 1), 1);
  scheduleMiniMonth = target.getFullYear() + '-' + schedulePad(target.getMonth() + 1);
  return pageSchedule();
}

function scheduleSelectDay(iso) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(String(iso || ''))) return;
  scheduleDate = iso;
  scheduleMiniMonth = '';
  scheduleHighlight = '';
  return pageSchedule();
}

function scheduleFocusEntry(entryId) {
  if (!entryId) return;
  scheduleHighlight = entryId;
  if (typeof document.querySelectorAll === 'function') {
    document.querySelectorAll('.sched-item.sched-highlight').forEach((node) => {
      if (node.classList) node.classList.remove('sched-highlight');
    });
  }
  const node = document.getElementById('sched-' + entryId);
  if (!node) return;
  if (node.classList) node.classList.add('sched-highlight');
  if (typeof node.scrollIntoView === 'function') node.scrollIntoView({ block: 'center' });
}

function scheduleReadRepeat(form) {
  const readEl = (name) => (typeof form.querySelector === 'function'
    ? form.querySelector('[name="' + name + '"]') : null);
  const repeatEl = readEl('repeat');
  const dateEl = readEl('date');
  const untilEl = readEl('repeat_until');
  const weekdays = [];
  if (typeof form.querySelectorAll === 'function') {
    Array.prototype.slice.call(form.querySelectorAll('[data-repeat-wd]')).forEach((btn) => {
      if (btn.getAttribute('aria-pressed') === 'true') {
        weekdays.push(Number(btn.getAttribute('data-repeat-wd')));
      }
    });
  }
  return {
    repeat: (repeatEl && String(repeatEl.value || '').trim()) || 'none',
    date: dateEl ? String(dateEl.value || '').trim() : '',
    until: untilEl ? String(untilEl.value || '').trim() : '',
    weekdays: weekdays,
  };
}

function scheduleUpdateRepeatPreview(editor) {
  if (!editor || typeof editor.querySelector !== 'function') return;
  const form = editor.querySelector('#schedule-form') || editor;
  if (!form || typeof form.querySelector !== 'function') return;
  const state = scheduleReadRepeat(form);
  const modes = typeof form.querySelectorAll === 'function'
    ? Array.prototype.slice.call(form.querySelectorAll('[data-repeat]')) : [];
  modes.forEach((btn) => {
    const active = btn.getAttribute('data-repeat') === state.repeat;
    if (btn.classList) btn.classList.toggle('active', active);
    btn.setAttribute('aria-pressed', active ? 'true' : 'false');
  });
  if (typeof form.querySelectorAll === 'function') {
    Array.prototype.slice.call(form.querySelectorAll('[data-repeat-wd]')).forEach((btn) => {
      const on = btn.getAttribute('aria-pressed') === 'true';
      if (btn.classList) btn.classList.toggle('active', on);
    });
  }
  const extra = form.querySelector('#sched-repeat-extra');
  const wdRow = form.querySelector('#sched-repeat-weekdays');
  const preview = form.querySelector('#sched-repeat-preview');
  if (extra) extra.hidden = state.repeat === 'none';
  if (wdRow) wdRow.hidden = state.repeat !== 'weekly';
  if (!preview) return;
  const setPreview = (text, isError) => {
    preview.textContent = text;
    if (preview.classList) preview.classList.toggle('is-error', !!isError);
  };
  if (state.repeat === 'none') { setPreview('', false); return; }
  if (state.repeat === 'weekly' && !state.weekdays.length) {
    setPreview(t('schedule.repeat.needWeekday'), true);
    return;
  }
  if (!state.until || state.until < state.date) {
    setPreview(t('schedule.repeat.rangeInvalid'), true);
    return;
  }
  const dates = scheduleExpandDates(state.date, state.repeat, state.until, state.weekdays);
  if (!dates.length) {
    setPreview(t('schedule.repeat.previewEmpty'), true);
    return;
  }
  if (dates.length > SCHEDULE_BATCH_MAX) {
    setPreview(t('schedule.repeat.previewCap', { max: SCHEDULE_BATCH_MAX, n: dates.length }), true);
    return;
  }
  setPreview(t('schedule.repeat.preview', {
    n: dates.length,
    from: dates[0],
    to: dates[dates.length - 1],
  }), false);
}

function wireScheduleForm() {
  const editor = document.getElementById('sched-editor');
  const form = document.getElementById('schedule-form');
  if (!form || typeof form.addEventListener !== 'function') return;
  if (editor && typeof editor.addEventListener === 'function' && !editor.__schedWired) {
    editor.__schedWired = true;
    editor.addEventListener('click', (event) => {
      const target = event.target;
      if (!target || typeof target.closest !== 'function') return;
      const closeBtn = target.closest('[data-sched-close]');
      if (closeBtn) {
        event.preventDefault();
        const entryId = form.getAttribute('data-entry-id') || '';
        if (entryId || __scheduleEditingId) actionScheduleCancel();
        else if (editor) editor.open = false;
        return;
      }
      const repeatBtn = target.closest('[data-repeat]');
      if (repeatBtn) {
        event.preventDefault();
        const mode = repeatBtn.getAttribute('data-repeat') || 'none';
        const repeatEl = form.querySelector('[name="repeat"]');
        if (repeatEl) repeatEl.value = mode;
        if (mode === 'weekly' && typeof form.querySelectorAll === 'function') {
          const wdBtns = Array.prototype.slice.call(form.querySelectorAll('[data-repeat-wd]'));
          const anyOn = wdBtns.some((btn) => btn.getAttribute('aria-pressed') === 'true');
          if (!anyOn) {
            const dateEl = form.querySelector('[name="date"]');
            const wd = scheduleIsoWeekday(dateEl ? dateEl.value : '');
            const match = wdBtns.filter((btn) => Number(btn.getAttribute('data-repeat-wd')) === wd)[0];
            if (match) match.setAttribute('aria-pressed', 'true');
          }
        }
        scheduleUpdateRepeatPreview(editor);
        return;
      }
      const wdBtn = target.closest('[data-repeat-wd]');
      if (wdBtn) {
        event.preventDefault();
        const on = wdBtn.getAttribute('aria-pressed') === 'true';
        wdBtn.setAttribute('aria-pressed', on ? 'false' : 'true');
        scheduleUpdateRepeatPreview(editor);
        return;
      }
      const spanBtn = target.closest('[data-repeat-span]');
      if (spanBtn) {
        event.preventDefault();
        const span = Number(spanBtn.getAttribute('data-repeat-span')) || 7;
        const dateEl = form.querySelector('[name="date"]');
        const untilEl = form.querySelector('[name="repeat_until"]');
        const startIso = dateEl && /^\d{4}-\d{2}-\d{2}$/.test(String(dateEl.value || ''))
          ? String(dateEl.value) : scheduleLocalDate(0);
        if (untilEl) untilEl.value = scheduleAddDays(startIso, span - 1);
        scheduleUpdateRepeatPreview(editor);
      }
    });
  }
  const onDateInput = (event) => {
    const target = event && event.target;
    if (!target || typeof target.matches !== 'function') return;
    if (target.matches('[name="date"], [name="repeat_until"]')) {
      scheduleUpdateRepeatPreview(editor);
    }
  };
  form.addEventListener('input', onDateInput);
  form.addEventListener('change', onDateInput);
  form.addEventListener('keydown', (event) => {
    if (!event || event.key !== 'Escape' || event.isComposing) return;
    if (!editor || !editor.open) return;
    event.preventDefault();
    const entryId = form.getAttribute('data-entry-id') || '';
    if (entryId || __scheduleEditingId) actionScheduleCancel();
    else editor.open = false;
  });
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const read = (name) => {
      const el = form.querySelector('[name="' + name + '"]');
      return el ? String(el.value || '').trim() : '';
    };
    const title = read('title');
    const date = read('date');
    const start = read('start');
    const end = read('end');
    if (!title || !date) {
      toast(t('schedule.formError'), 'bad');
      return;
    }
    if (start && end && end <= start) {
      toast(t('schedule.endBeforeStart'), 'bad');
      return;
    }
    const body = {
      title: title,
      date: date,
      course_id: read('course_id'),
      kind: read('kind') || 'study',
      start: start,
      end: end,
      notes: read('notes'),
    };
    const entryId = form.getAttribute('data-entry-id') || '';
    const button = form.querySelector('button[type="submit"]');
    const originalLabel = button ? String(button.textContent || '') : '';
    if (button) button.disabled = true;
    try {
      if (entryId) {
        const saved = await api('/schedule/' + encodeURIComponent(entryId), { method: 'PATCH', body: body });
        scheduleDate = date;
        scheduleWeek = false;
        scheduleHighlight = saved.entry_id;
        toast(t('schedule.updated'), 'ok');
        __scheduleEditingId = null;
        await route();
        return;
      }
      const repeat = read('repeat') || 'none';
      const repeatUntil = read('repeat_until');
      const weekdays = [];
      if (typeof form.querySelectorAll === 'function') {
        Array.prototype.slice.call(form.querySelectorAll('[data-repeat-wd]')).forEach((btn) => {
          if (btn.getAttribute('aria-pressed') === 'true') {
            weekdays.push(Number(btn.getAttribute('data-repeat-wd')));
          }
        });
      }
      if (repeat === 'weekly' && !weekdays.length) {
        toast(t('schedule.repeat.needWeekday'), 'bad');
        return;
      }
      if (repeat !== 'none' && (!repeatUntil || repeatUntil < date)) {
        toast(t('schedule.repeat.rangeInvalid'), 'bad');
        return;
      }
      const targetDates = scheduleExpandDates(date, repeat, repeatUntil, weekdays);
      if (!targetDates.length) {
        toast(t('schedule.repeat.previewEmpty'), 'bad');
        return;
      }
      if (targetDates.length > SCHEDULE_BATCH_MAX) {
        toast(t('schedule.repeat.previewCap', { max: SCHEDULE_BATCH_MAX, n: targetDates.length }), 'bad');
        return;
      }
      if (targetDates.length === 1) {
        const saved = await api('/schedule', { method: 'POST', body: body });
        scheduleDate = targetDates[0];
        scheduleWeek = (scheduleView !== 'day');
        scheduleHighlight = saved.entry_id;
        toast(t('schedule.created'), 'ok');
        __scheduleEditingId = null;
        await route();
        return;
      }
      let created = 0;
      let failed = 0;
      let firstId = '';
      let lastErr = '';
      for (let i = 0; i < targetDates.length; i += 1) {
        if (button) button.textContent = t('schedule.repeat.creating', { done: i + 1, total: targetDates.length });
        const itemBody = {
          title: title,
          date: targetDates[i],
          course_id: body.course_id,
          kind: body.kind,
          start: body.start,
          end: body.end,
          notes: body.notes,
        };
        try {
          const saved = await api('/schedule', { method: 'POST', body: itemBody });
          created += 1;
          if (!firstId && saved && saved.entry_id) firstId = saved.entry_id;
        } catch (err) {
          failed += 1;
          lastErr = err && err.message ? String(err.message) : '';
        }
      }
      if (created > 0) {
        scheduleDate = targetDates[0];
        scheduleWeek = (scheduleView !== 'day');
        scheduleHighlight = firstId;
      }
      if (failed === 0) {
        toast(t('schedule.repeat.createdBatch', { n: created }), 'ok');
      } else {
        toast(t('schedule.repeat.partialFailed', { ok: created, fail: failed }) +
          (lastErr ? ' — ' + lastErr : ''), 'bad');
      }
      __scheduleEditingId = null;
      await route();
    } catch (err) {
      toast(t('schedule.saveFailed') + ' [' + err.code + '] ' + err.message, 'bad');
    } finally {
      if (button) {
        button.disabled = false;
        const inDoc = !(button.ownerDocument && button.ownerDocument.body &&
          typeof button.ownerDocument.body.contains === 'function' &&
          !button.ownerDocument.body.contains(button));
        if (inDoc && originalLabel) button.textContent = originalLabel;
      }
    }
  });
}

function actionScheduleEdit(entryId) {
  __scheduleEditingId = entryId || null;
  return pageSchedule().then(() => document.querySelector('#schedule-form [name="title"]')?.focus());
}

function actionScheduleCancel() {
  __scheduleEditingId = null;
  return pageSchedule();
}

async function actionScheduleToggle(entryId, status) {
  if (!entryId) return;
  try {
    await api('/schedule/' + encodeURIComponent(entryId), {
      method: 'PATCH',
      body: { status: status === 'done' ? 'done' : 'planned' },
    });
    if (status === 'done') toast(t('schedule.markedDone'), 'ok');
    else toast(t('schedule.markedPlanned'), 'ok');
    await pageSchedule();
  } catch (err) {
    toast(t('schedule.saveFailed') + ' [' + err.code + '] ' + err.message, 'bad');
  }
}

async function actionScheduleDelete(entryId) {
  if (!entryId) return;
  if (!confirmDestructive(t('schedule.confirmDelete'))) return;
  try {
    await api('/schedule/' + encodeURIComponent(entryId), { method: 'DELETE' });
    toast(t('schedule.deleted'), 'ok');
    if (__scheduleEditingId === entryId) __scheduleEditingId = null;
    await pageSchedule();
  } catch (err) {
    toast(t('schedule.saveFailed') + ' [' + err.code + '] ' + err.message, 'bad');
  }
}

function scheduleBrowse(date, week) {
  scheduleDate = date;
  scheduleWeek = week;
  scheduleMiniMonth = '';
  if (week) scheduleView = 'week';
  scheduleHighlight = '';
  __scheduleEditingId = null;
  return pageSchedule();
}

async function scheduleOpenForm(prefillDate) {
  if (__scheduleEditingId) await actionScheduleCancel();
  const editor = document.getElementById('sched-editor');
  if (!editor) return;
  editor.open = true;
  const form = document.getElementById('schedule-form');
  if (form && typeof form.querySelector === 'function') {
    const dateInput = form.querySelector('[name="date"]');
    const prefill = /^\d{4}-\d{2}-\d{2}$/.test(String(prefillDate || '')) ? String(prefillDate) : '';
    const stored = /^\d{4}-\d{2}-\d{2}$/.test(String(scheduleDate || '')) ? String(scheduleDate) : '';
    const targetDate = prefill || stored;
    if (dateInput && targetDate) dateInput.value = targetDate;
    const startDate = (dateInput && /^\d{4}-\d{2}-\d{2}$/.test(String(dateInput.value || '')))
      ? String(dateInput.value) : scheduleLocalDate(0);
    const untilInput = form.querySelector('[name="repeat_until"]');
    if (untilInput) untilInput.value = scheduleAddDays(startDate, 27);
    const repeatInput = form.querySelector('[name="repeat"]');
    if (repeatInput) repeatInput.value = 'none';
    if (typeof form.querySelectorAll === 'function') {
      Array.prototype.slice.call(form.querySelectorAll('[data-repeat-wd]')).forEach((btn) => {
        btn.setAttribute('aria-pressed', 'false');
        if (btn.classList) btn.classList.remove('active');
      });
    }
    scheduleUpdateRepeatPreview(editor);
    const title = form.querySelector('[name="title"]');
    if (title && typeof title.focus === 'function') title.focus();
  }
  if (typeof editor.scrollIntoView === 'function') editor.scrollIntoView({ block: 'nearest' });
}

/** 从日历格内 + 打开表单: 展开编辑器并把日期预填为点击的那一天。 */
function scheduleOpenFormOn(dateIso) {
  return scheduleOpenForm(dateIso);
}
