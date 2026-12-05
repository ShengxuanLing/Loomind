/*
 * 日程 (``#/schedule``) —— 用户自己登记课堂 / 自学时间块。
 *
 * 与「今日」页的区别: 今日页回答“今天有什么课 / 哪些材料没处理”(**事实**);
 * 日程页回答“我打算什么时候学什么”(**计划**)。一条日程由用户 (或经确认的
 * 助手) 写下来, 到点后可以标记完成 —— 它不依赖任何证据链。
 *
 * 数据口径:
 *   - 一条日程必须挂在一门课程上 (全项目的数据都以课程为作用域);
 *   - 页面默认展示「过去 7 天 → 未来 30 天」, 不把整学期的条目一次铺开;
 *   - 日期区间只是**浏览窗口**, 不是数据的生命周期 —— 换窗口只是重取一次。
 */
'use strict';

/** 正在编辑的日程 ID (null = 新增)。只活在内存里:
 *  编辑不是一种跨会话偏好, 刷新后回到“新增”最可预期。 */
let __scheduleEditingId = null;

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
 *  提交按钮文案随之变化 —— “添加”和“保存修改”是两种不同承诺。 */
function scheduleForm(entries, today) {
  const editing = __scheduleEditingId
    ? (entries || []).filter((e) => e.entry_id === __scheduleEditingId)[0]
    : null;
  const courseId = (editing && editing.course_id) || state.courseId ||
    ((__courseCache[0] || {}).course_id || '');
  const value = (key, fallback) => esc((editing && editing[key]) || fallback || '');
  return '<div id="sched-form-anchor"></div><div class="card sched-form-card">' +
    '<div class="card-head"><h2>' + esc(editing ? t('schedule.editTitle') : t('schedule.addTitle')) + '</h2>' +
    '<span class="tiny muted">' + esc(t('schedule.formHint')) + '</span></div>' +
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
    '<label class="field"><span>' + esc(t('schedule.field.notes')) + '</span>' +
      '<textarea name="notes" rows="2" maxlength="2000">' + value('notes') + '</textarea></label>' +
    '<div class="sched-form-actions">' +
      '<button type="submit" class="primary">' +
        esc(editing ? t('schedule.save') : t('schedule.create')) + '</button>' +
      (editing
        ? '<button type="button" class="small" data-action="schedule-cancel">' +
          esc(t('schedule.cancelEdit')) + '</button>'
        : '') +
    '</div></form></div>';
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
  return '<article class="sched-item" data-status="' + esc(entry.status) + '"' +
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

// ---------------------------------------------------------------- 页面

async function pageSchedule() {
  markActiveNav('#/schedule');
  const today = scheduleLocalDate(0);
  const from = scheduleAddDays(today, -7);
  const to = scheduleAddDays(today, 30);
  const data = await api('/schedule', { query: { from: from, to: to } });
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

  const counts = scheduleCounts(entries, serverToday);
  const groups = scheduleGroups(entries);
  // 今天的组如果不存在, 也要在页面上给出“今天没有安排” —— 否则用户会以为
  // 页面只显示“有数据的日子”, 而不是“这段时间的日程”。
  if (!groups.some((g) => g.date === serverToday)) {
    groups.push({ date: serverToday, items: [] });
    groups.sort((a, b) => (a.date < b.date ? -1 : (a.date > b.date ? 1 : 0)));
  }

  setView(
    '<div class="page-head"><h1>' + esc(t('schedule.title')) + '</h1>' +
    '<p class="subtitle">' + esc(t('schedule.subtitle')) + '</p></div>' +

    '<div class="card"><div class="card-head"><h2>' + esc(t('schedule.overview')) + '</h2>' +
      '<span class="tiny muted">' + esc(t('schedule.range', { from: from, to: to })) + '</span></div>' +
      '<div class="sched-summary">' +
        scheduleMetric(t('schedule.todayLabel'), counts.today) +
        scheduleMetric(t('schedule.weekLabel'), counts.week) +
        scheduleMetric(t('schedule.plannedLabel'), counts.planned) +
        scheduleMetric(t('schedule.doneLabel'), counts.done) +
      '</div></div>' +

    scheduleForm(entries, serverToday) +

    (groups.length
      ? groups.map((group) => (group.items.length
          ? scheduleDaySection(group, serverToday)
          : '<section class="sched-day' + (group.date === serverToday ? ' sched-day-today' : '') + '" data-date="' + esc(group.date) + '">' +
            '<header class="sched-day-head"><h2>' + esc(scheduleDayLabel(group.date, serverToday)) +
            '</h2><span class="tiny muted">' + esc(group.date) + '</span></header>' +
            // 今天的组用引导性文案，其他日期用通用文案。
            (group.date === serverToday
              ? '<div class="empty">' + esc(t('schedule.emptyToday')) +
                '</div>' +
                '<p class="small muted">' + esc(t('schedule.addTodayHint')) + ' '
                  + '<a href="#sched-form-anchor">' + esc(t('schedule.goToAddForm')) + '</a></p>'
              : emptyState(t('schedule.empty')) +
                '<p class="small muted">' + esc(t('schedule.emptyHint')) + '</p>') +
            '</section>'
        )).join('')
      : '<div class="card">' + emptyState(t('schedule.empty')) + '</div>')
  );
  wireScheduleForm();
}

// ---------------------------------------------------------------- 交互

function wireScheduleForm() {
  const form = document.getElementById('schedule-form');
  if (!form || typeof form.addEventListener !== 'function') return;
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
    if (button) button.disabled = true;
    try {
      if (entryId) await api('/schedule/' + encodeURIComponent(entryId), { method: 'PATCH', body: body });
      else await api('/schedule', { method: 'POST', body: body });
      if (entryId) toast(t('schedule.updated'), 'ok');
      else toast(t('schedule.created'), 'ok');
      __scheduleEditingId = null;
      // route() 必须 await: 它重建 #view, 不 await 的话 finally 里的
      // button.disabled 落在已脱离文档的旧节点上 (课程表单踩过同一个坑)。
      await route();
    } catch (err) {
      toast(t('schedule.saveFailed') + ' [' + err.code + '] ' + err.message, 'bad');
    } finally {
      if (button) button.disabled = false;
    }
  });
}

function actionScheduleEdit(entryId) {
  __scheduleEditingId = entryId || null;
  return pageSchedule();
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
