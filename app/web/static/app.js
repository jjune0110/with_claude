'use strict';
(() => {
  const $app = document.getElementById('app');
  const $overlay = document.getElementById('overlay-root');
  const $toast = document.getElementById('toast');
  const state = { user: null, lockMinutes: 10, tab: 'students', classId: '' };
  let lastActivity = Date.now();
  let lastPing = 0;
  let toastTimer = null;
  let seq = 0;

  const MEMO_WARNING = '[주의] 이 메모는 담당 강사를 포함한 모든 사용자에게 보입니다. '
    + '가정 사정(이혼·질병·경제 상황 등), 주민등록번호, 계좌 정보 등 민감한 내용은 입력하지 마십시오. '
    + '연락·응대 시 필요한 최소한의 업무 정보만 기재해 주십시오.';
  const STATUSES = ['수강중', '휴원', '종료'];

  // ------------------------------------------------------------------ 기본 도구
  class ApiError extends Error {
    constructor(message, status, code) { super(message); this.status = status; this.code = code; }
  }

  async function api(method, path, body) {
    const options = { method, credentials: 'same-origin', cache: 'no-store', headers: { 'X-Requested-With': 'academy' } };
    if (body !== undefined) {
      options.headers['Content-Type'] = 'application/json';
      options.body = JSON.stringify(body);
    }
    let res;
    try {
      res = await fetch(path, options);
    } catch (e) {
      throw new ApiError('서버에 연결할 수 없습니다. 프로그램(검은 콘솔 창)이 실행 중인지 확인하십시오.', 0, 'network');
    }
    let data = {};
    try { data = await res.json(); } catch (e) { /* 본문 없음 */ }
    if (!res.ok) {
      if (res.status === 401 && data.code === 'login') sessionExpired();
      throw new ApiError(data.error || '처리하지 못했습니다.', res.status, data.code || '');
    }
    return data;
  }

  // 모든 화면 값은 textContent(createTextNode)로만 넣는다. innerHTML 은 사용하지 않는다.
  function h(tag, props, ...children) {
    const el = document.createElement(tag);
    let value;
    for (const [key, val] of Object.entries(props || {})) {
      if (val === null || val === undefined || val === false) continue;
      if (key === 'class') el.className = val;
      else if (key === 'value') value = val;
      else if (key === 'checked') el.checked = true;
      else if (key.startsWith('on') && typeof val === 'function') el.addEventListener(key.slice(2), val);
      else el.setAttribute(key, val === true ? '' : String(val));
    }
    for (const child of children.flat(Infinity)) {
      if (child === null || child === undefined || child === false) continue;
      el.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    if (value !== undefined) el.value = value;
    return el;
  }

  function toast(message, isError) {
    $toast.textContent = message;
    $toast.className = 'toast show' + (isError ? ' error' : '');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { $toast.className = 'toast'; }, 3000);
  }

  function guard(fn) {
    return async (...args) => {
      try {
        await fn(...args);
      } catch (err) {
        if (err instanceof ApiError) {
          if (err.code !== 'login') toast(err.message, true);
        } else {
          console.error(err);
          toast('오류가 발생했습니다.', true);
        }
      }
    };
  }

  const safeGet = (key) => { try { return localStorage.getItem(key); } catch (e) { return null; } };
  const safeSet = (key, value) => { try { localStorage.setItem(key, value); } catch (e) { /* 무시 */ } };
  const sname = (o) => o.student_label || o.student_name;
  const fmtMoney = (n) => Number(n).toLocaleString('ko-KR') + '원';

  const btn = (text, onclick, cls) => h('button', { type: 'button', class: ('btn ' + (cls || '')).trim(), onclick }, text);
  const card = (title, ...body) => h('section', { class: 'card' }, h('h3', {}, title), body);
  const actions = (...items) => h('div', { class: 'actions' }, items);
  const kv = (rows) => h('dl', { class: 'kv' }, rows.filter(Boolean).map(([k, v]) => [h('dt', {}, k), h('dd', {}, v)]));

  function table(headers, rows, emptyText) {
    const body = rows.length
      ? rows.map((cells) => h('tr', {}, cells.map((c) => h('td', {}, c))))
      : [h('tr', {}, h('td', { colspan: headers.length, class: 'muted' }, emptyText || '내역이 없습니다.'))];
    return h('div', { class: 'table-wrap' }, h('table', { class: 'tbl' },
      h('thead', {}, h('tr', {}, headers.map((t) => h('th', {}, t)))), h('tbody', {}, body)));
  }

  // ------------------------------------------------------------------ 대화상자
  function closeModals() { $overlay.replaceChildren(); }

  function fieldEl(spec, initial, inputs) {
    const id = 'f' + (++seq);
    const kind = spec.kind || 'text';
    const val = initial[spec.key] === undefined || initial[spec.key] === null ? '' : initial[spec.key];
    let input;
    if (kind === 'select') {
      input = h('select', { id, value: String(val) },
        (spec.options || []).map((o) => h('option', { value: String(o.value) }, o.label)));
      // 초기값이 목록에 없으면 브라우저는 아무것도 선택하지 않으므로 첫 항목을 선택해 둔다.
      if (input.options.length && ![...input.options].some((o) => o.value === String(val))) input.selectedIndex = 0;
    } else if (kind === 'textarea') {
      input = h('textarea', { id, rows: spec.rows || 4, maxlength: spec.maxlength, value: String(val) });
    } else if (kind === 'checkbox') {
      input = h('input', { id, type: 'checkbox', checked: !!val });
    } else {
      input = h('input', { id, type: kind, value: String(val), maxlength: spec.maxlength, inputmode: spec.inputmode, placeholder: spec.placeholder });
    }
    inputs[spec.key] = input;
    if (kind === 'checkbox') {
      return h('div', { class: 'field' }, h('label', { class: 'check', for: id }, input, spec.text || spec.label),
        spec.hint && h('div', { class: 'hint' }, spec.hint));
    }
    return h('div', { class: 'field' }, h('label', { for: id }, spec.label), input, spec.hint && h('div', { class: 'hint' }, spec.hint));
  }

  function readValues(inputs) {
    const values = {};
    for (const [key, el] of Object.entries(inputs)) values[key] = el.type === 'checkbox' ? el.checked : el.value;
    return values;
  }

  function formModal({ title, intro, fields, initial, submitText, onSubmit }) {
    return new Promise((resolve) => {
      const inputs = {};
      const errorBox = h('div', { class: 'form-error', role: 'alert' });
      const submitBtn = h('button', { type: 'submit', class: 'btn primary' }, submitText || '확인');
      const form = h('form', { autocomplete: 'off', novalidate: true },
        intro && h('p', { class: 'intro' }, intro),
        fields.map((spec) => fieldEl(spec, initial || {}, inputs)),
        errorBox,
        h('div', { class: 'buttons' }, h('button', { type: 'button', class: 'btn', onclick: () => finish(null) }, '취소'), submitBtn));
      const overlay = h('div', { class: 'overlay' },
        h('div', { class: 'modal', role: 'dialog', 'aria-modal': 'true', 'aria-label': title }, h('h2', {}, title), form));
      function finish(result) { overlay.remove(); resolve(result); }
      overlay.addEventListener('keydown', (e) => { if (e.key === 'Escape') finish(null); });
      form.addEventListener('submit', async (e) => {
        e.preventDefault();
        errorBox.textContent = '';
        submitBtn.disabled = true;
        try {
          const result = await onSubmit(readValues(inputs));
          finish(result === undefined ? true : result);
        } catch (err) {
          if (err instanceof ApiError) errorBox.textContent = err.message;
          else { console.error(err); errorBox.textContent = '오류가 발생했습니다.'; }
          submitBtn.disabled = false;
        }
      });
      $overlay.append(overlay);
      const first = form.querySelector('input:not([type=checkbox]), select, textarea');
      if (first) first.focus();
    });
  }

  function confirmModal(message, okText) {
    return new Promise((resolve) => {
      const done = (answer) => { overlay.remove(); resolve(answer); };
      const overlay = h('div', { class: 'overlay' }, h('div', { class: 'modal', role: 'alertdialog', 'aria-modal': 'true' },
        h('p', { class: 'intro' }, message),
        h('div', { class: 'buttons' }, btn('취소', () => done(false)), btn(okText || '확인', () => done(true), 'primary'))));
      overlay.addEventListener('keydown', (e) => { if (e.key === 'Escape') done(false); });
      $overlay.append(overlay);
      overlay.querySelector('.primary').focus();
    });
  }

  // ------------------------------------------------------------------ 로그인 / 잠금
  function sessionExpired() {
    if (!state.user) return;
    state.user = null;
    showLogin('자동 잠금 또는 세션 만료로 로그아웃되었습니다. 다시 로그인하십시오.');
  }

  async function showLogin(message) {
    state.user = null;
    closeModals();
    $app.replaceChildren();
    let s;
    try {
      s = await api('GET', '/api/state');
    } catch (e) {
      $app.append(h('p', { class: 'fatal' }, e.message));
      return;
    }
    state.lockMinutes = s.lock_minutes;
    if (!s.has_users) { renderSetup(); return; }
    const { users } = await api('GET', '/api/login-users');
    renderLogin(users, message);
  }

  function loginShell(lead, ...body) {
    return h('div', { class: 'center-wrap' }, h('div', { class: 'login-card' },
      h('h1', {}, '학원 학생 관리'), h('p', { class: 'lead' }, lead), body));
  }

  function renderLogin(users, message) {
    const msg = h('div', { class: 'form-msg', role: 'alert' }, message || '');
    const select = h('select', { id: 'login-user' }, users.map((u) => h('option', { value: u.id }, `${u.name} (${u.role})`)));
    const last = safeGet('academyLastUser');
    if (last && users.some((u) => String(u.id) === last)) select.value = last;
    const pin = h('input', { id: 'login-pin', type: 'password', inputmode: 'numeric', maxlength: 6, autocomplete: 'off' });
    const form = h('form', { novalidate: true },
      h('div', { class: 'field' }, h('label', { for: 'login-user' }, '사용자'), select),
      h('div', { class: 'field' }, h('label', { for: 'login-pin' }, 'PIN'), pin),
      h('button', { type: 'submit', class: 'btn primary' }, '로그인'), msg);
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      msg.textContent = '';
      try {
        const res = await api('POST', '/api/login', { user_id: select.value, pin: pin.value });
        safeSet('academyLastUser', select.value);
        state.user = res.user;
        state.tab = 'students';
        state.classId = '';
        markActivity();
        renderApp();
      } catch (err) {
        if (!(err instanceof ApiError)) throw err;
        msg.textContent = err.message;
        pin.value = '';
        pin.focus();
      }
    });
    $app.replaceChildren(loginShell('사용자를 선택하고 PIN을 입력하십시오.', form));
    pin.focus();
  }

  function renderSetup() {
    const msg = h('div', { class: 'form-msg', role: 'alert' });
    const inputs = {};
    const fields = [
      { key: 'name', label: '이름', maxlength: 30 },
      { key: 'pin', label: 'PIN (숫자 4~6자리)', kind: 'password', inputmode: 'numeric', maxlength: 6 },
      { key: 'pin2', label: 'PIN 확인', kind: 'password', inputmode: 'numeric', maxlength: 6 },
    ];
    const form = h('form', { novalidate: true }, fields.map((f) => fieldEl(f, { name: '원장' }, inputs)),
      h('button', { type: 'submit', class: 'btn primary' }, '원장 계정 만들기'), msg);
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      msg.textContent = '';
      try {
        const res = await api('POST', '/api/setup', readValues(inputs));
        state.user = res.user;
        state.tab = 'students';
        state.classId = '';
        markActivity();
        renderApp();
      } catch (err) {
        if (!(err instanceof ApiError)) throw err;
        msg.textContent = err.message;
      }
    });
    $app.replaceChildren(loginShell('최초 실행입니다. 원장 계정을 만드십시오.', form));
  }

  async function endSession(kind, message) {
    state.user = null;
    try { await api('POST', kind === 'lock' ? '/api/lock' : '/api/logout'); } catch (e) { /* 무시 */ }
    await showLogin(message);
  }

  async function quit() {
    if (!(await confirmModal('프로그램을 종료하시겠습니까?\n종료하면 이 화면도 사용할 수 없게 됩니다.', '종료'))) return;
    await api('POST', '/api/shutdown');
    state.user = null;
    closeModals();
    $app.replaceChildren(h('div', { class: 'center-wrap' }, h('div', { class: 'login-card' },
      h('h1', {}, '종료되었습니다'), h('p', { class: 'lead' }, '이 창은 닫으셔도 됩니다.'))));
  }

  // 무입력 자동 잠금: 서버 세션도 같은 시간이 지나면 만료된다.
  function markActivity() {
    lastActivity = Date.now();
    if (state.user && lastActivity - lastPing > 20000) {
      lastPing = lastActivity;
      api('POST', '/api/ping').catch(() => {});
    }
  }
  ['keydown', 'mousedown', 'mousemove', 'touchstart', 'wheel'].forEach((name) =>
    document.addEventListener(name, markActivity, { passive: true }));
  setInterval(() => {
    if (state.user && Date.now() - lastActivity > state.lockMinutes * 60000) {
      endSession('lock', '자동 잠금되었습니다. 다시 로그인하십시오.');
    }
  }, 1000);

  // ------------------------------------------------------------------ 메인 화면
  const TABS = [
    { id: 'students', label: '학생', view: viewStudents },
    { id: 'families', label: '가족', view: viewFamilies },
    { id: 'attendance', label: '출결', view: viewAttendance },
    { id: 'grades', label: '성적·진도', view: viewGrades },
    { id: 'notify', label: '알림', view: viewNotify },
    { id: 'billing', label: '수납', view: viewBilling, director: true },
    { id: 'classes', label: '수업·특강', view: viewClasses, director: true },
    { id: 'users', label: '사용자', view: viewUsers, director: true },
    { id: 'settings', label: '설정', view: viewSettings, director: true },
    { id: 'history', label: '이력', view: viewHistory, director: true },
  ];

  function renderApp() {
    closeModals();
    const user = state.user;
    const tabs = TABS.filter((t) => !t.director || user.is_director);
    if (!tabs.some((t) => t.id === state.tab)) state.tab = 'students';
    const content = h('main', { class: 'content' });
    const buttons = {};
    const nav = h('nav', { class: 'tabs', role: 'tablist' }, tabs.map((t) => {
      buttons[t.id] = h('button', { type: 'button', role: 'tab', class: 'tab', onclick: () => show(t.id) }, t.label);
      return buttons[t.id];
    }));
    function show(id) {
      state.tab = id;
      tabs.forEach((t) => { buttons[t.id].className = 'tab' + (t.id === id ? ' active' : ''); });
      content.replaceChildren();
      tabs.find((t) => t.id === id).view(content);
    }
    const header = h('header', { class: 'topbar' },
      h('h1', {}, '학원 학생 관리'), h('div', { class: 'spacer' }),
      h('span', { class: 'who' }, `사용자: ${user.name} (${user.role})`),
      btn('잠금', () => endSession('lock', '잠금되었습니다. 다시 로그인하십시오.')),
      btn('로그아웃', () => endSession('logout', '')),
      user.is_director && btn('프로그램 종료', guard(quit), 'danger'));
    $app.replaceChildren(header, nav, content);
    show(state.tab);
  }

  // ------------------------------------------------------------------ 학생
  function viewStudents(root) {
    const dir = state.user.is_director;
    let sid = null;
    let query = '';
    let timer = null;
    let cur = null;
    const listEl = h('ul', { class: 'list' });
    const detailEl = h('div', {});
    const search = h('input', {
      type: 'search', class: 'search', placeholder: '이름 검색', 'aria-label': '이름 검색',
      oninput: (e) => {
        clearTimeout(timer);
        timer = setTimeout(guard(async () => { query = e.target.value.trim(); await loadList(); }), 250);
      },
    });

    async function loadList() {
      const { students } = await api('GET', '/api/students?q=' + encodeURIComponent(query));
      listEl.replaceChildren(...(students.length
        ? students.map((s) => h('li', { class: s.id === sid ? 'active' : '' },
          h('button', { type: 'button', onclick: guard(() => select(s.id)) }, h('span', {}, s.label), h('span', { class: 'muted' }, s.grade))))
        : [h('li', { class: 'empty' }, '학생이 없습니다.')]));
    }

    async function select(id) { sid = id; await Promise.all([loadList(), loadDetail()]); }

    async function loadDetail() {
      if (sid === null) {
        cur = null;
        detailEl.replaceChildren(h('p', { class: 'empty' }, '왼쪽 목록에서 학생을 선택하십시오.'));
        return;
      }
      const d = await api('GET', `/api/students/${sid}`);
      cur = d;
      const s = d.student;
      const rows = d.enrollments.map((e) => {
        const cells = [e.class_name, e.class_type, h('span', { class: 'badge' }, e.status), e.status_changed_at,
          e.effective_status !== e.status ? h('span', { class: 'badge alert' }, '특강 기간 종료 → 종료로 간주') : ''];
        if (dir) {
          cells.push(h('div', { class: 'row-actions' },
            btn('상태 변경', guard(() => changeStatus(e)), 'small'), btn('취소', guard(() => removeEnrollment(e)), 'small danger')));
        }
        return cells;
      });
      detailEl.replaceChildren(
        card('수업정보 (전체 공개)', kv([['이름', s.name], s.label !== s.name && ['구분 표시', s.label], ['학년', s.grade || '-'], dir && ['가족', d.family_name || '-'], dir && ['미납', unpaidText(d.unpaid)]]),
          dir && actions(btn('수정', guard(editStudent)), btn('학생 삭제', guard(deleteStudent), 'danger'))),
        card('개인정보 (원장·담당 강사)',
          d.private
            ? kv([['연락처', d.private.phone || '-'], ['주소', d.private.address || '-'], ['학교', d.private.school || '-']])
            : h('p', { class: 'warn' }, d.private_error),
          dir && actions(btn('수정', guard(editPrivate)))),
        card('수강 내역', table(['수업', '유형', '상태', '상태 변경일', '비고'].concat(dir ? [''] : []), rows),
          dir && actions(btn('수강 등록', guard(enroll)))),
        attendanceCard(d.attendance), recordsCard(d.records));
    }

    async function familyOptions() {
      const { families } = await api('GET', '/api/families');
      return [{ value: '', label: '(없음)' }].concat(families.map((f) => ({ value: f.id, label: `${f.name} (#${f.id})` })));
    }
    const studentFields = (options) => [
      { key: 'name', label: '이름', maxlength: 100 },
      { key: 'grade', label: '학년', maxlength: 20, hint: '예: 초5, 중1. 같은 이름의 학생이 있으면 학년과 A·B가 자동으로 붙어 구분됩니다.' },
      { key: 'family_id', label: '가족', kind: 'select', options },
    ];

    async function addStudent() {
      const options = await familyOptions();
      const id = await formModal({
        title: '학생 추가', fields: studentFields(options), initial: { family_id: '' },
        onSubmit: async (v) => (await api('POST', '/api/students', v)).id,
      });
      if (id) { query = ''; search.value = ''; await select(id); }
    }

    async function editStudent() {
      const options = await familyOptions();
      const s = cur.student;
      const ok = await formModal({
        title: '학생 수정', fields: studentFields(options),
        initial: { name: s.name, grade: s.grade, family_id: s.family_id },
        onSubmit: (v) => api('PUT', `/api/students/${s.id}`, v),
      });
      if (ok) await select(s.id);
    }

    async function deleteStudent() {
      if (!(await confirmModal('선택한 학생을 삭제하시겠습니까?\n(개인정보도 함께 삭제됩니다)', '삭제'))) return;
      await api('DELETE', `/api/students/${sid}`);
      sid = null;
      await Promise.all([loadList(), loadDetail()]);
    }

    async function editPrivate() {
      const ok = await formModal({
        title: '개인정보 수정',
        fields: [{ key: 'phone', label: '연락처', maxlength: 30 }, { key: 'address', label: '주소', maxlength: 200 },
          { key: 'school', label: '학교', maxlength: 60 }],
        initial: cur.private || {},
        onSubmit: (v) => api('PUT', `/api/students/${sid}/private`, v),
      });
      if (ok) await loadDetail();
    }

    async function enroll() {
      const { classes } = await api('GET', '/api/classes');
      if (!classes.length) { toast("먼저 '수업·특강' 탭에서 수업을 등록하십시오.", true); return; }
      const ok = await formModal({
        title: '수강 등록',
        fields: [{ key: 'class_id', label: '수업', kind: 'select', options: classes.map((c) => ({ value: c.id, label: `${c.name} [${c.type}]` })) },
          { key: 'start_date', label: '시작일', kind: 'date' }],
        initial: { start_date: new Date().toLocaleDateString('sv-SE') },
        onSubmit: (v) => api('POST', `/api/students/${sid}/enrollments`, v),
      });
      if (ok) await loadDetail();
    }

    async function changeStatus(e) {
      const ok = await formModal({
        title: `수강 상태 변경 - ${e.class_name}`,
        fields: [{ key: 'status', label: '상태', kind: 'select', options: STATUSES.map((v) => ({ value: v, label: v })) },
          { key: 'date', label: '변경일', kind: 'date', hint: '휴원·종료일 또는 복귀일. 수강중으로 복귀하면 열람 유예 기간이 초기화됩니다.' }],
        initial: { status: e.status, date: new Date().toLocaleDateString('sv-SE') },
        onSubmit: (v) => api('PUT', `/api/enrollments/${e.id}`, v),
      });
      if (ok) await loadDetail();
    }

    async function removeEnrollment(e) {
      if (!(await confirmModal(`'${e.class_name}' 수강 등록을 취소(삭제)하시겠습니까?\n상태를 '종료'로 바꾸는 것과 달리 이력이 남지 않습니다.`, '삭제'))) return;
      await api('DELETE', `/api/enrollments/${e.id}`);
      await loadDetail();
    }

    root.append(h('div', { class: 'split' },
      h('aside', { class: 'sidebar' }, h('div', { class: 'tools' }, search, dir && btn('추가', guard(addStudent), 'primary')), listEl),
      detailEl));
    guard(async () => { await loadList(); await loadDetail(); })();
  }

  // ------------------------------------------------------------------ 가족
  function viewFamilies(root) {
    const dir = state.user.is_director;
    let fid = null;
    const listEl = h('ul', { class: 'list' });
    const detailEl = h('div', {});

    async function loadList() {
      const { families } = await api('GET', '/api/families');
      listEl.replaceChildren(...(families.length
        ? families.map((f) => h('li', { class: f.id === fid ? 'active' : '' },
          h('button', { type: 'button', onclick: guard(() => select(f.id)) }, h('span', {}, f.name))))
        : [h('li', { class: 'empty' }, dir ? '가족이 없습니다.' : '담당 학생이 속한 가족이 없습니다.')]));
    }

    async function select(id) { fid = id; await Promise.all([loadList(), loadDetail()]); }

    async function loadDetail() {
      if (fid === null) {
        detailEl.replaceChildren(h('p', { class: 'empty' }, '왼쪽 목록에서 가족을 선택하십시오.'));
        return;
      }
      let d;
      try {
        d = await api('GET', `/api/families/${fid}`);
      } catch (err) {
        if (err.code === 'denied') {
          fid = null;
          detailEl.replaceChildren(h('p', { class: 'empty' }, '열람 권한이 없습니다.'));
          await loadList();
          return;
        }
        throw err;
      }
      const family = d.family;
      const area = h('textarea', { maxlength: 500, 'aria-label': '가족 메모', value: family.memo });
      const counter = h('span', {}, `${[...family.memo].length}/500자`);
      area.addEventListener('input', () => { counter.textContent = `${[...area.value].length}/500자`; });
      const meta = family.memo_updated_at ? `최종 수정: ${family.memo_updated_by || '-'} / ${family.memo_updated_at}` : '';
      const guardianRows = d.guardians.map((g) => {
        const cells = [g.name, g.relation, g.phone, g.contact_restricted ? h('span', { class: 'badge alert' }, '연락 제한') : ''];
        if (dir) {
          cells.push(h('div', { class: 'row-actions' },
            btn('수정', guard(() => editGuardian(g)), 'small'), btn('삭제', guard(() => deleteGuardian(g)), 'small danger')));
        }
        return cells;
      });
      detailEl.replaceChildren(
        card(`${family.name} - 구성원 (학생)`, table(['이름', '학년'], d.students.map((s) => [s.label, s.grade]), '구성원이 없습니다.'),
          dir && actions(btn('이름 변경', guard(() => renameFamily(family))), btn('가족 삭제', guard(deleteFamily), 'danger'))),
        card('보호자 (가족 공통 연락처)',
          table(['이름', '관계', '연락처', '연락 제한'].concat(dir ? [''] : []), guardianRows, '등록된 보호자가 없습니다.'),
          dir && actions(btn('보호자 추가', guard(addGuardian)))),
        card('가족 메모 (원장·강사 열람, 500자 이내)', h('p', { class: 'warn' }, MEMO_WARNING),
          h('div', { class: 'memo' }, area,
            h('div', { class: 'foot' }, h('span', {}, meta), h('span', { class: 'spacer' }), counter,
              btn('메모 저장', guard(() => saveMemo(area.value)), 'primary')))));
    }

    async function saveMemo(text) {
      await api('PUT', `/api/families/${fid}/memo`, { memo: text });
      toast('메모를 저장했습니다.');
      await loadDetail();
    }

    async function addFamily() {
      const id = await formModal({
        title: '가족 추가', fields: [{ key: 'name', label: '가족 이름', maxlength: 100, hint: '예: 김민수 가족' }],
        onSubmit: async (v) => (await api('POST', '/api/families', v)).id,
      });
      if (id) await select(id);
    }

    async function renameFamily(family) {
      const ok = await formModal({
        title: '가족 이름 변경', fields: [{ key: 'name', label: '가족 이름', maxlength: 100 }], initial: { name: family.name },
        onSubmit: (v) => api('PUT', `/api/families/${family.id}`, v),
      });
      if (ok) await select(family.id);
    }

    async function deleteFamily() {
      if (!(await confirmModal('선택한 가족을 삭제하시겠습니까?\n(보호자 정보도 함께 삭제됩니다)', '삭제'))) return;
      await api('DELETE', `/api/families/${fid}`);
      fid = null;
      await Promise.all([loadList(), loadDetail()]);
    }

    const guardianFields = [
      { key: 'name', label: '이름', maxlength: 100 },
      { key: 'relation', label: '관계', maxlength: 30, hint: '예: 어머니, 아버지' },
      { key: 'phone', label: '연락처', maxlength: 30 },
      { key: 'contact_restricted', label: '연락 제한', kind: 'checkbox', text: '알림 발송 대상에서 제외 (알림 기능에서 사용)' },
    ];

    async function addGuardian() {
      const ok = await formModal({
        title: '보호자 추가', fields: guardianFields,
        onSubmit: (v) => api('POST', `/api/families/${fid}/guardians`, v),
      });
      if (ok) await loadDetail();
    }

    async function editGuardian(g) {
      const ok = await formModal({
        title: '보호자 수정', fields: guardianFields,
        initial: { name: g.name, relation: g.relation, phone: g.phone, contact_restricted: !!g.contact_restricted },
        onSubmit: (v) => api('PUT', `/api/guardians/${g.id}`, v),
      });
      if (ok) await loadDetail();
    }

    async function deleteGuardian(g) {
      if (!(await confirmModal(`보호자 '${g.name}' 정보를 삭제하시겠습니까?`, '삭제'))) return;
      await api('DELETE', `/api/guardians/${g.id}`);
      await loadDetail();
    }

    root.append(h('div', { class: 'split' },
      h('aside', { class: 'sidebar' },
        dir && h('div', { class: 'tools' }, btn('가족 추가', guard(addFamily), 'primary')),
        !dir && h('p', { class: 'muted' }, '담당 학생이 속한 가족만 표시됩니다.'), listEl),
      detailEl));
    guard(async () => { await loadList(); await loadDetail(); })();
  }

  // ------------------------------------------------------------------ 수업·특강 (원장)
  function viewClasses(root) {
    const holder = h('div', {});
    const classFields = [
      { key: 'name', label: '수업 이름', maxlength: 100 },
      { key: 'type', label: '유형', kind: 'select', options: [{ value: '정규', label: '정규' }, { value: '특강', label: '특강' }] },
      { key: 'start_date', label: '시작일', kind: 'date', hint: '특강은 시작일·종료일 필수, 정규는 비워도 됩니다.' },
      { key: 'end_date', label: '종료일', kind: 'date' },
      { key: 'fee', label: '금액(원)', inputmode: 'numeric', maxlength: 12, hint: '정규: 월 수강료 / 특강: 전체 기간 총액(1회 청구)' },
    ];

    async function load() {
      const { classes } = await api('GET', '/api/classes');
      const rows = classes.map((c) => [c.name, c.type, c.start_date ? `${c.start_date} ~ ${c.end_date}` : '-', fmtMoney(c.fee),
        c.teachers || '(미지정)',
        h('div', { class: 'row-actions' }, btn('수정', guard(() => edit(c)), 'small'), btn('강사 지정', guard(() => assign(c)), 'small'),
          btn('삭제', guard(() => remove(c)), 'small danger'))]);
      holder.replaceChildren(card('수업·특강', table(['수업', '유형', '기간', '금액 (정규: 월 / 특강: 총액)', '담당 강사', ''], rows, '등록된 수업이 없습니다.'),
        actions(btn('수업 추가', guard(add), 'primary'))));
    }

    async function add() {
      const ok = await formModal({
        title: '수업 추가', fields: classFields, initial: { type: '정규', fee: '0' },
        onSubmit: (v) => api('POST', '/api/classes', v),
      });
      if (ok) await load();
    }

    async function edit(c) {
      const ok = await formModal({
        title: '수업 수정', fields: classFields,
        initial: { name: c.name, type: c.type, start_date: c.start_date || '', end_date: c.end_date || '', fee: String(c.fee) },
        onSubmit: (v) => api('PUT', `/api/classes/${c.id}`, v),
      });
      if (ok) await load();
    }

    async function remove(c) {
      if (!(await confirmModal(`'${c.name}' 수업을 삭제하시겠습니까?`, '삭제'))) return;
      await api('DELETE', `/api/classes/${c.id}`);
      await load();
    }

    async function assign(c) {
      const { candidates, selected } = await api('GET', `/api/classes/${c.id}/teachers`);
      if (!candidates.length) { toast("먼저 '사용자' 탭에서 강사 계정을 추가하십시오.", true); return; }
      const initial = {};
      candidates.forEach((t) => { initial[`t${t.id}`] = selected.includes(t.id); });
      const ok = await formModal({
        title: `강사 지정 - ${c.name}`,
        intro: '담당 강사로 지정하면, 이 수업을 수강하는 학생의 개인정보를 열람할 수 있습니다.',
        fields: candidates.map((t) => ({ key: `t${t.id}`, label: t.name, kind: 'checkbox', text: t.name })),
        initial,
        onSubmit: (v) => api('PUT', `/api/classes/${c.id}/teachers`,
          { user_ids: candidates.filter((t) => v[`t${t.id}`]).map((t) => t.id) }),
      });
      if (ok) await load();
    }

    root.append(holder);
    guard(load)();
  }

  // ------------------------------------------------------------------ 사용자 (원장)
  function viewUsers(root) {
    const holder = h('div', {});
    const pinFields = [
      { key: 'pin', label: 'PIN', kind: 'password', inputmode: 'numeric', maxlength: 6, hint: '숫자 4~6자리' },
      { key: 'pin2', label: 'PIN 확인', kind: 'password', inputmode: 'numeric', maxlength: 6 },
    ];

    async function load() {
      const { users } = await api('GET', '/api/users');
      const rows = users.map((u) => [u.name, u.role, h('span', { class: u.active ? 'badge' : 'badge alert' }, u.active ? '사용' : '중지'),
        h('div', { class: 'row-actions' }, btn('PIN 재설정', guard(() => resetPin(u)), 'small'),
          btn(u.active ? '사용 중지' : '사용 재개', guard(() => toggle(u)), 'small'))]);
      holder.replaceChildren(card('사용자', table(['이름', '역할', '상태', ''], rows), actions(btn('사용자 추가', guard(add), 'primary'))));
    }

    async function add() {
      const ok = await formModal({
        title: '사용자 추가',
        fields: [{ key: 'name', label: '이름', maxlength: 30 },
          { key: 'role', label: '역할', kind: 'select', options: [{ value: '강사', label: '강사' }, { value: '원장', label: '원장' }] }].concat(pinFields),
        initial: { role: '강사' },
        onSubmit: (v) => api('POST', '/api/users', v),
      });
      if (ok) await load();
    }

    async function resetPin(u) {
      const ok = await formModal({
        title: `PIN 재설정 - ${u.name}`, fields: pinFields,
        onSubmit: (v) => api('PUT', `/api/users/${u.id}/pin`, v),
      });
      if (ok) toast('PIN을 변경했습니다.');
    }

    async function toggle(u) {
      await api('PUT', `/api/users/${u.id}/active`, { active: !u.active });
      await load();
    }

    root.append(holder);
    guard(load)();
  }

  // ------------------------------------------------------------------ 설정·백업 (원장)
  function viewSettings(root) {
    const numeric = { inputmode: 'numeric', maxlength: 3 };
    const specs = [
      { key: 'academy_name', label: '학원 이름 (알림 문구의 {학원명})', maxlength: 30 },
      { key: 'grace_leave_months', label: '휴원 후 개인정보 열람 유예 (개월)', hint: '0~36, 기본 3', ...numeric },
      { key: 'grace_end_months', label: '수강 종료 후 개인정보 열람 유예 (개월)', hint: '0~36, 기본 1', ...numeric },
      { key: 'auto_lock_minutes', label: '무입력 자동 잠금 (분)', hint: '1~120, 기본 10', ...numeric },
      { key: 'backup_keep', label: '백업 보관 개수', hint: '1~365, 기본 30. 초과하면 오래된 것부터 삭제합니다.', ...numeric },
      { key: 'backup_extra_dir', label: '추가 백업 폴더', maxlength: 300,
        hint: '외장 디스크·클라우드 동기화 폴더의 전체 경로 (비우면 사용 안 함). 예: D:\\백업' },
    ];
    const holder = h('div', {});
    const backupHolder = h('div', {});
    let inputs = {};

    async function load() {
      const values = await api('GET', '/api/settings');
      inputs = {};
      holder.replaceChildren(card('설정', specs.map((spec) => fieldEl(spec, values, inputs)),
        h('p', { class: 'hint' }, '변경한 유예 기간은 진행 중인 건에도 즉시 적용됩니다.'),
        actions(btn('저장', guard(save), 'primary'))));
      await loadBackups();
    }

    async function save() {
      const res = await api('PUT', '/api/settings', readValues(inputs));
      state.lockMinutes = res.auto_lock_minutes;
      toast('저장했습니다.');
      await load();
    }

    const fmtSize = (bytes) => (bytes >= 1048576 ? `${(bytes / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`);

    async function loadBackups() {
      const info = await api('GET', '/api/backups');
      backupHolder.replaceChildren(card('백업',
        h('p', { class: 'hint' }, '자동 백업: 프로그램 시작 시(마지막 백업 후 24시간 경과·변경 있음), 종료 시(변경 있음)에 만들어집니다. '
          + '복원: 프로그램을 종료한 뒤 프로그램 폴더의 restore.py 를 실행하십시오.'),
        h('p', { class: 'muted' }, `보관 폴더: ${info.dir}${info.extra_dir ? ` · 추가 폴더: ${info.extra_dir} (${info.extra_count}개)` : ''}`),
        info.has_changes ? h('p', { class: 'warn' }, '마지막 백업 이후 변경된 내용이 있습니다.') : null,
        table(['백업 파일', '크기', '만든 시각'], info.backups.slice(0, 10).map((b) => [b.name, fmtSize(b.size), b.modified]), '백업이 없습니다.'),
        actions(btn('지금 백업', guard(runBackup), 'primary'))));
    }

    async function runBackup() {
      const res = await api('POST', '/api/backups/run', {});
      toast(`백업했습니다: ${res.name}${res.errors.length ? ` (주의: ${res.errors[0]})` : ''}`, res.errors.length > 0);
      await loadBackups();
    }

    root.append(holder, backupHolder);
    guard(load)();
  }

  // ------------------------------------------------------------------ 2단계 공통
  const today = () => new Date().toLocaleDateString('sv-SE');
  function shiftDay(iso, n) {
    const d = new Date(iso + 'T00:00:00');
    d.setDate(d.getDate() + n);
    return d.toLocaleDateString('sv-SE');
  }
  function shiftMonth(month, n) {
    const [y, m] = (month || today().slice(0, 7)).split('-').map(Number);
    const d = new Date(y, m - 1 + n, 1);
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;
  }
  const fmtNum = (n) => (Number.isInteger(n) ? String(n) : String(+Number(n).toFixed(2)));
  const fmtScore = (r) => `${fmtNum(r.score)} / ${fmtNum(r.max_score)} (${Math.round((r.score / r.max_score) * 100)}%)`;
  const unpaidText = (u) => (u && u.count ? `${u.count}건 / ${fmtMoney(u.total)}` : '없음');
  const ATT_STATUSES = ['출석', '결석', '지각', '보강완료'];

  function attendanceCard(att) {
    const c = att.counts;
    return card('출결 (수업정보)',
      h('p', { class: 'muted' }, `최근 ${att.days}일: 출석 ${c['출석']} · 결석 ${c['결석']} · 지각 ${c['지각']} · 보강완료 ${c['보강완료']}`),
      table(['날짜', '수업', '상태', '보강 일자'], att.recent.slice(0, 10).map((r) =>
        [r.date, r.class_name, h('span', { class: r.status === '결석' ? 'badge alert' : 'badge' }, r.status), r.makeup_date || '']),
      '출결 기록이 없습니다.'));
  }

  function recordsCard(records) {
    return card('성적·진도 (수업정보)', table(['날짜', '수업', '구분', '내용', '점수'], records.slice(0, 10).map((r) =>
      [r.date, r.class_name, r.kind, r.kind === '성적' ? r.title : r.note, r.kind === '성적' ? fmtScore(r) : '']),
    '성적·진도 기록이 없습니다.'));
  }

  async function loadClassSelect(selectEl) {
    const { classes } = await api('GET', '/api/class-options');
    selectEl.replaceChildren(...classes.map((c) =>
      h('option', { value: String(c.id) }, `${c.name} [${c.type}]${c.editable ? '' : ' (조회 전용)'}`)));
    if (classes.some((c) => String(c.id) === state.classId)) selectEl.value = state.classId;
    return classes;
  }

  // ------------------------------------------------------------------ 출결
  function viewAttendance(root) {
    const sel = h('select', { 'aria-label': '수업' });
    const dateInput = h('input', { type: 'date', 'aria-label': '날짜', value: today() });
    const holder = h('div', {});
    let editable = false;

    async function load() {
      if (!sel.value) return;
      state.classId = sel.value;
      const sheet = await api('GET', `/api/classes/${sel.value}/attendance?date=${encodeURIComponent(dateInput.value || today())}`);
      editable = sheet.editable;
      render(sheet);
    }

    function render(sheet) {
      if (!sheet.rows.length) {
        holder.replaceChildren(card(`출결부 - ${sheet.date}`, h('p', { class: 'empty' }, '해당 일자에 수강 중인 학생이 없습니다.')));
        return;
      }
      const summaryEl = h('span', { class: 'muted' });
      const controls = sheet.rows.map((row) => {
        const status = h('select', { 'aria-label': `${sname(row)} 출결`, value: row.status, disabled: !editable },
          [{ v: '', t: '(미입력)' }].concat(ATT_STATUSES.map((s) => ({ v: s, t: s }))).map((o) => h('option', { value: o.v }, o.t)));
        const makeup = h('input', { type: 'date', 'aria-label': `${sname(row)} 보강 일자`, value: row.makeup_date || '' });
        const sync = () => {
          makeup.disabled = !editable || status.value !== '보강완료';
          if (status.value !== '보강완료') makeup.value = '';
          summary();
        };
        status.addEventListener('change', sync);
        return { row, status, makeup, sync };
      });
      function summary() {
        const n = { '': 0 };
        ATT_STATUSES.forEach((s) => { n[s] = 0; });
        controls.forEach((c) => { n[c.status.value] += 1; });
        summaryEl.textContent = `출석 ${n['출석']} · 결석 ${n['결석']} · 지각 ${n['지각']} · 보강완료 ${n['보강완료']} · 미입력 ${n['']}`;
      }
      const allPresent = () => {
        controls.forEach((c) => { if (!c.status.value) { c.status.value = '출석'; c.sync(); } });
      };
      const save = guard(async () => {
        const entries = controls.map((c) => ({ enrollment_id: c.row.enrollment_id, status: c.status.value, makeup_date: c.makeup.value }));
        const res = await api('PUT', `/api/classes/${sel.value}/attendance`, { date: sheet.date, entries });
        toast(`${res.saved}건 저장${res.cleared ? `, ${res.cleared}건 삭제` : ''}했습니다.`);
        await load();
      });
      holder.replaceChildren(card(`출결부 - ${sheet.date}`,
        !editable && h('p', { class: 'warn' }, '담당 수업이 아니므로 조회만 가능합니다.'),
        editable && h('p', { class: 'hint' }, "'보강완료'는 결석한 수업을 보강한 경우에 선택하고 보강 일자를 입력합니다. '(미입력)'으로 두고 저장하면 해당 일자 기록이 삭제됩니다."),
        table(['이름', '학년', '출결', '보강 일자'], controls.map((c) => [sname(c.row), c.row.grade, c.status, c.makeup])),
        h('div', { class: 'actions' }, editable && btn('저장', save, 'primary'), editable && btn('미입력 전원 출석', allPresent), summaryEl)));
      controls.forEach((c) => c.sync());
    }

    const go = (n) => guard(() => { dateInput.value = shiftDay(dateInput.value || today(), n); return load(); });
    sel.addEventListener('change', guard(load));
    dateInput.addEventListener('change', guard(load));
    root.append(h('div', { class: 'toolbar' }, sel, btn('◀', go(-1), 'small'), dateInput, btn('▶', go(1), 'small'),
      btn('오늘', guard(() => { dateInput.value = today(); return load(); }), 'small')), holder);
    guard(async () => {
      const classes = await loadClassSelect(sel);
      if (!classes.length) { holder.replaceChildren(h('p', { class: 'empty' }, '등록된 수업이 없습니다.')); return; }
      await load();
    })();
  }

  // ------------------------------------------------------------------ 성적·진도
  function viewGrades(root) {
    const sel = h('select', { 'aria-label': '수업' });
    const holder = h('div', {});
    let editable = false;

    async function load() {
      if (!sel.value) return;
      state.classId = sel.value;
      const res = await api('GET', `/api/classes/${sel.value}/grades`);
      editable = res.editable;
      const rows = res.records.map((r) => {
        const cells = [r.date, h('span', { class: 'badge' }, r.kind), sname(r), r.kind === '성적' ? r.title : r.note,
          r.kind === '성적' ? fmtScore(r) : '', r.recorded_by || ''];
        if (editable) {
          cells.push(h('div', { class: 'row-actions' },
            btn('수정', guard(() => editRecord(r)), 'small'), btn('삭제', guard(() => removeRecord(r)), 'small danger')));
        }
        return cells;
      });
      holder.replaceChildren(card('성적·진도 기록',
        !editable && h('p', { class: 'warn' }, '담당 수업이 아니므로 조회만 가능합니다.'),
        table(['날짜', '구분', '학생', '내용', '점수', '입력자'].concat(editable ? [''] : []), rows, '기록이 없습니다.'),
        editable && actions(btn('성적 입력', guard(addScores), 'primary'), btn('진도 입력', guard(addProgress)))));
    }

    async function roster() {
      const { rows } = await api('GET', `/api/classes/${sel.value}/roster?date=${encodeURIComponent(today())}`);
      if (!rows.length) toast('수강 중인 학생이 없습니다.', true);
      return rows;
    }

    async function addScores() {
      const rows = await roster();
      if (!rows.length) return;
      const fields = [
        { key: 'date', label: '날짜', kind: 'date' },
        { key: 'title', label: '평가명', maxlength: 100, hint: '예: 4월 단원평가' },
        { key: 'max_score', label: '만점', inputmode: 'decimal', maxlength: 7 },
      ].concat(rows.map((r, i) => ({
        key: `s${r.enrollment_id}`, label: sname(r), inputmode: 'decimal', maxlength: 7,
        hint: i === 0 ? '점수 입력 (빈 칸은 저장하지 않습니다)' : null })));
      const ok = await formModal({
        title: '성적 입력', fields, initial: { date: today(), max_score: '100' },
        onSubmit: (v) => {
          const scores = {};
          rows.forEach((r) => { scores[r.enrollment_id] = v[`s${r.enrollment_id}`]; });
          return api('POST', `/api/classes/${sel.value}/scores`, { date: v.date, title: v.title, max_score: v.max_score, scores });
        },
      });
      if (ok) { toast(`${ok.count}건 저장했습니다.`); await load(); }
    }

    async function addProgress() {
      const rows = await roster();
      if (!rows.length) return;
      const ok = await formModal({
        title: '진도 입력',
        fields: [
          { key: 'date', label: '날짜', kind: 'date' },
          { key: 'target', label: '대상', kind: 'select',
            options: [{ value: '', label: '수업 전체 학생' }].concat(rows.map((r) => ({ value: r.enrollment_id, label: sname(r) }))) },
          { key: 'note', label: '진도 내용', kind: 'textarea', maxlength: 500, hint: '예: 교재 p.45~60, 이차방정식 풀이' },
        ],
        initial: { date: today(), target: '' },
        onSubmit: (v) => api('POST', `/api/classes/${sel.value}/progress`, { date: v.date, note: v.note, enrollment_id: v.target }),
      });
      if (ok) { toast(`${ok.count}건 저장했습니다.`); await load(); }
    }

    async function editRecord(r) {
      const fields = r.kind === '성적'
        ? [{ key: 'date', label: '날짜', kind: 'date' }, { key: 'title', label: '평가명', maxlength: 100 },
          { key: 'score', label: '점수', inputmode: 'decimal', maxlength: 7 }, { key: 'max_score', label: '만점', inputmode: 'decimal', maxlength: 7 }]
        : [{ key: 'date', label: '날짜', kind: 'date' }, { key: 'note', label: '진도 내용', kind: 'textarea', maxlength: 500 }];
      const ok = await formModal({
        title: `${r.kind} 수정 - ${sname(r)}`, fields,
        initial: { date: r.date, title: r.title, score: r.score, max_score: r.max_score, note: r.note },
        onSubmit: (v) => api('PUT', `/api/grade-records/${r.id}`, v),
      });
      if (ok) await load();
    }

    async function removeRecord(r) {
      if (!(await confirmModal(`${sname(r)} 학생의 ${r.kind} 기록을 삭제하시겠습니까?`, '삭제'))) return;
      await api('DELETE', `/api/grade-records/${r.id}`);
      await load();
    }

    sel.addEventListener('change', guard(load));
    root.append(h('div', { class: 'toolbar' }, sel), holder);
    guard(async () => {
      const classes = await loadClassSelect(sel);
      if (!classes.length) { holder.replaceChildren(h('p', { class: 'empty' }, '등록된 수업이 없습니다.')); return; }
      await load();
    })();
  }

  // ------------------------------------------------------------------ 수납 (원장)
  function generateModal(defaultMonth) {
    return new Promise((resolve) => {
      let rows = [];
      let checks = [];
      let previewMonth = '';
      const monthInput = h('input', { type: 'text', value: defaultMonth, maxlength: 7, placeholder: 'YYYY-MM', 'aria-label': '청구월' });
      const msg = h('div', { class: 'form-error', role: 'alert' });
      const body = h('div', {});
      const countEl = h('span', { class: 'muted' });
      const genBtn = h('button', { type: 'button', class: 'btn primary' }, '선택한 대상 청구 생성');
      genBtn.disabled = true;
      const overlay = h('div', { class: 'overlay' }, h('div', { class: 'modal wide', role: 'dialog', 'aria-modal': 'true', 'aria-label': '월 청구 생성' },
        h('h2', {}, '월 청구 생성'),
        h('p', { class: 'intro' }, '정규 수업 수강생에게 월 수강료를 청구합니다. 제외할 대상은 체크를 해제하십시오.\n월 중 시작·휴원·종료 건은 비고에 표시되며, 필요하면 생성 후 금액 조정을 사용하십시오.'),
        h('div', { class: 'toolbar' }, h('span', {}, '청구월'), monthInput, btn('미리보기', () => preview(), 'small')),
        msg, body,
        h('div', { class: 'buttons' }, countEl, h('span', { class: 'spacer' }), btn('닫기', () => finish(null)), genBtn)));
      function finish(result) { overlay.remove(); resolve(result); }
      function refreshCount() {
        const n = checks.filter((c) => c.checked && !c.disabled).length;
        countEl.textContent = checks.length ? `선택 ${n}건` : '';
        genBtn.disabled = n === 0;
      }
      function clearPreview() { rows = []; checks = []; previewMonth = ''; body.replaceChildren(); refreshCount(); }
      async function preview() {
        msg.textContent = '';
        const month = monthInput.value.trim();
        try {
          rows = (await api('GET', '/api/billing/preview?month=' + encodeURIComponent(month))).rows;
        } catch (e) {
          if (!(e instanceof ApiError)) throw e;
          msg.textContent = e.message;
          clearPreview();
          return;
        }
        previewMonth = month;
        checks = rows.map((r) => h('input', { type: 'checkbox', checked: !r.billed, disabled: r.billed, 'aria-label': `${sname(r)} ${r.class_name}` }));
        checks.forEach((c) => c.addEventListener('change', refreshCount));
        const all = h('input', {
          type: 'checkbox', checked: true, 'aria-label': '전체 선택',
          onchange: (e) => { checks.forEach((c) => { if (!c.disabled) c.checked = e.target.checked; }); refreshCount(); },
        });
        body.replaceChildren(rows.length
          ? table(['', '학생', '수업', '금액', '비고'], rows.map((r, i) =>
            [checks[i], sname(r), r.class_name, fmtMoney(r.fee), r.billed ? h('span', { class: 'badge' }, '이미 청구됨') : r.note]))
          : h('p', { class: 'empty' }, '청구 대상이 없습니다.'));
        const firstTh = body.querySelector('thead th');
        if (firstTh && rows.length) firstTh.append(all);
        refreshCount();
      }
      monthInput.addEventListener('input', clearPreview);
      overlay.addEventListener('keydown', (e) => { if (e.key === 'Escape') finish(null); });
      genBtn.addEventListener('click', async () => {
        genBtn.disabled = true;
        msg.textContent = '';
        const ids = rows.filter((r, i) => checks[i].checked && !checks[i].disabled).map((r) => r.enrollment_id);
        try {
          const res = await api('POST', '/api/billing/generate', { month: previewMonth, enrollment_ids: ids });
          finish({ ...res, month: previewMonth });
        } catch (e) {
          if (!(e instanceof ApiError)) throw e;
          msg.textContent = e.message;
          genBtn.disabled = false;
        }
      });
      $overlay.append(overlay);
      preview();
    });
  }

  function viewBilling(root) {
    let mode = 'invoices';
    let month = today().slice(0, 7);
    let status = '';
    let keyword = '';
    let timer = null;
    const seg = h('div', { class: 'seg' });
    const resultEl = h('div', {});
    const monthInput = h('input', { type: 'text', value: month, maxlength: 7, placeholder: 'YYYY-MM (비우면 전체)', 'aria-label': '청구월' });
    const statusSel = h('select', { 'aria-label': '상태' }, [['', '전체 상태'], ['미납', '미납'], ['납부', '납부']].map(([v, t]) => h('option', { value: v }, t)));
    const searchInput = h('input', { type: 'search', placeholder: '학생 이름', 'aria-label': '학생 이름' });
    const controls = h('div', { class: 'toolbar' },
      btn('◀', () => setMonth(shiftMonth(month, -1)), 'small'), monthInput, btn('▶', () => setMonth(shiftMonth(month, 1)), 'small'),
      statusSel, searchInput, h('span', { class: 'spacer' }), btn('월 청구 생성', guard(generate), 'primary'));

    function renderSeg() {
      seg.replaceChildren(btn('청구 내역', () => setMode('invoices'), mode === 'invoices' ? 'primary' : ''),
        btn('미납 현황', () => setMode('unpaid'), mode === 'unpaid' ? 'primary' : ''));
      controls.className = mode === 'invoices' ? 'toolbar' : 'toolbar is-hidden';
    }
    const setMode = (m) => { mode = m; renderSeg(); guard(load)(); };
    const setMonth = (m) => { month = m; monthInput.value = m; guard(load)(); };
    monthInput.addEventListener('change', () => { month = monthInput.value.trim(); guard(load)(); });
    statusSel.addEventListener('change', () => { status = statusSel.value; guard(load)(); });
    searchInput.addEventListener('input', () => {
      clearTimeout(timer);
      timer = setTimeout(() => { keyword = searchInput.value.trim(); guard(load)(); }, 250);
    });

    const load = () => (mode === 'invoices' ? loadInvoices() : loadUnpaid());

    async function loadInvoices() {
      const qs = new URLSearchParams();
      if (month) qs.set('month', month);
      if (status) qs.set('status', status);
      if (keyword) qs.set('q', keyword);
      const { invoices, totals } = await api('GET', '/api/invoices?' + qs.toString());
      const rows = invoices.map((i) => {
        const adj = i.adjust_amount
          ? h('div', {}, `${i.adjust_amount > 0 ? '+' : ''}${i.adjust_amount.toLocaleString('ko-KR')}원`,
            h('div', { class: 'hint' }, `${i.adjust_reason}${i.adjusted_by ? ` · ${i.adjusted_by}` : ''}`))
          : '-';
        const acts = i.status === '미납'
          ? [btn('납부 처리', guard(() => payInvoice(i)), 'small primary'), btn('금액 조정', guard(() => adjustInvoice(i)), 'small'),
            btn('삭제', guard(() => removeInvoice(i)), 'small danger')]
          : [btn('납부 취소', guard(() => unpayInvoice(i)), 'small')];
        return [sname(i), i.class_name, i.type, i.billing_month, fmtMoney(i.amount), adj, fmtMoney(i.final_amount),
          h('span', { class: i.status === '미납' ? 'badge alert' : 'badge' }, i.status), i.paid_date || '', h('div', { class: 'row-actions' }, acts)];
      });
      resultEl.replaceChildren(
        h('p', { class: 'totals' }, `청구 ${fmtMoney(totals.billed)} · 납부 ${fmtMoney(totals.paid)} · 미납 ${fmtMoney(totals.unpaid)} (${totals.count}건)`),
        card('청구 내역', table(['학생', '수업', '유형', '청구월', '금액', '조정', '최종', '상태', '납부일', ''], rows,
          '청구 내역이 없습니다. 월 청구 생성을 이용하십시오.')));
    }

    async function loadUnpaid() {
      const res = await api('GET', '/api/billing/unpaid');
      if (!res.groups.length) { resultEl.replaceChildren(card('미납 현황', h('p', { class: 'empty' }, '미납 내역이 없습니다.'))); return; }
      resultEl.replaceChildren(
        h('p', { class: 'totals' }, `미납 합계 ${fmtMoney(res.total)} (${res.count}건)`),
        ...res.groups.map((g) => card(
          `${g.label}${g.is_family ? ' (가족 합산)' : ''} - ${fmtMoney(g.total)} / ${g.count}건 · 가장 오래된 청구 ${g.oldest_month}`,
          table(['학생', '수업', '유형', '청구월', '금액', ''], g.items.map((it) => [sname(it), it.class_name, it.type,
            it.billing_month, fmtMoney(it.final_amount), btn('납부 처리', guard(() => payInvoice(it)), 'small primary')])))));
    }

    async function generate() {
      const res = await generateModal(month || today().slice(0, 7));
      if (!res) return;
      toast(`${res.created}건 청구를 생성했습니다.${res.skipped ? ` (중복 ${res.skipped}건 제외)` : ''}`);
      mode = 'invoices';
      month = res.month;
      monthInput.value = month;
      renderSeg();
      await load();
    }

    async function payInvoice(i) {
      const ok = await formModal({
        title: '납부 처리', intro: `납부 금액: ${fmtMoney(i.final_amount)}`,
        fields: [{ key: 'paid_date', label: '납부일', kind: 'date' }], initial: { paid_date: today() },
        onSubmit: (v) => api('PUT', `/api/invoices/${i.id}/pay`, v),
      });
      if (ok) await load();
    }

    async function unpayInvoice(i) {
      if (!(await confirmModal(`${sname(i)} - ${i.class_name} (${i.billing_month}) 납부를 취소하시겠습니까?`, '납부 취소'))) return;
      await api('PUT', `/api/invoices/${i.id}/unpay`, {});
      await load();
    }

    async function adjustInvoice(i) {
      const ok = await formModal({
        title: `금액 조정 - ${sname(i)}`,
        intro: `청구 금액 ${fmtMoney(i.amount)} 기준으로 조정합니다.\n감액은 -10000 처럼 음수, 가산은 양수로 입력하고, 0을 입력하면 조정이 해제됩니다.`,
        fields: [{ key: 'adjust_amount', label: '조정 금액(원)', inputmode: 'numeric', maxlength: 10 },
          { key: 'reason', label: '사유', maxlength: 100, hint: '조정 금액이 0이 아니면 필수입니다.' }],
        initial: { adjust_amount: String(i.adjust_amount || 0), reason: i.adjust_reason || '' },
        onSubmit: (v) => api('PUT', `/api/invoices/${i.id}/adjust`, v),
      });
      if (ok) await load();
    }

    async function removeInvoice(i) {
      if (!(await confirmModal(`${sname(i)} - ${i.class_name} (${i.billing_month}) 청구를 삭제하시겠습니까?`, '삭제'))) return;
      await api('DELETE', `/api/invoices/${i.id}`);
      await load();
    }

    renderSeg();
    root.append(seg, controls, resultEl);
    guard(load)();
  }

  // ------------------------------------------------------------------ 알림
  const NOTIFY_TYPES = [['결석', '결석 안내'], ['미납', '미납 안내'], ['성적', '성적 안내']];
  const recipientsText = (list) => list.map((r) => `${r.name}${r.relation ? `(${r.relation})` : ''} ${r.phone}`).join(' / ');

  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      toast('복사했습니다.');
      return;
    } catch (e) { /* 아래 대체 방법 사용 */ }
    const area = h('textarea', { 'aria-hidden': 'true' });
    document.body.append(area);
    area.value = text;
    area.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
    area.remove();
    toast(ok ? '복사했습니다.' : '복사하지 못했습니다. 문구를 직접 선택해 복사하십시오.', !ok);
  }

  function viewNotify(root) {
    const dir = state.user.is_director;
    let mode = 'create';
    let historyStatus = '';
    const seg = h('div', { class: 'seg' });
    const body = h('div', {});
    const MODES = [['create', '알림 만들기'], ['history', '발송 대기·이력']].concat(dir ? [['templates', '문구 설정']] : []);

    function setMode(id) {
      mode = id;
      seg.replaceChildren(...MODES.map(([key, label]) => btn(label, () => setMode(key), key === mode ? 'primary' : '')));
      body.replaceChildren();
      ({ create: createPane, history: historyPane, templates: templatePane })[id](body);
    }

    // ---- 알림 만들기 ----
    function createPane(container) {
      const typeSel = h('select', { 'aria-label': '알림 종류' },
        NOTIFY_TYPES.filter(([v]) => dir || v !== '미납').map(([v, t]) => h('option', { value: v }, t)));
      const dateInput = h('input', { type: 'date', value: today(), 'aria-label': '날짜' });
      const fromInput = h('input', { type: 'date', value: shiftDay(today(), -14), 'aria-label': '기준일' });
      const classSel = h('select', { 'aria-label': '수업' });
      const dateWrap = h('label', { class: 'inline' }, '날짜', dateInput);
      const fromWrap = h('label', { class: 'inline' }, '기준일(이후 성적)', fromInput);
      const classWrap = h('label', { class: 'inline' }, '수업', classSel);
      const resultEl = h('div', {});
      let classes = [];
      let last = null;

      function sync() {
        const t = typeSel.value;
        dateWrap.className = t === '결석' ? 'inline' : 'inline is-hidden';
        fromWrap.className = t === '성적' ? 'inline' : 'inline is-hidden';
        classWrap.className = t === '미납' ? 'inline is-hidden' : 'inline';
        const options = (t === '결석' ? [h('option', { value: '' }, '전체 수업')] : [])
          .concat(classes.map((c) => h('option', { value: String(c.id) }, `${c.name} [${c.type}]`)));
        classSel.replaceChildren(...options);
        resultEl.replaceChildren();
      }

      async function load() {
        const t = typeSel.value;
        const qs = new URLSearchParams({ type: t });
        const params = { type: t };
        if (t === '결석') {
          params.date = dateInput.value || today();
          qs.set('date', params.date);
          if (classSel.value) { params.class_id = classSel.value; qs.set('class_id', classSel.value); }
        }
        if (t === '성적') {
          if (!classSel.value) { toast('수업을 선택하십시오.', true); return; }
          params.class_id = classSel.value;
          params.date_from = fromInput.value;
          qs.set('class_id', classSel.value);
          qs.set('date_from', fromInput.value);
        }
        const { items } = await api('GET', '/api/notifications/preview?' + qs.toString());
        last = { params, items };
        renderItems();
      }

      function renderItems() {
        const { params, items } = last;
        if (!items.length) {
          resultEl.replaceChildren(card('대상', h('p', { class: 'empty' }, '대상이 없습니다.')));
          return;
        }
        const checks = items.map((it) => h('input', { type: 'checkbox', checked: it.creatable && !it.exists,
          disabled: !it.creatable || it.exists, 'aria-label': `${it.title} 선택` }));
        const countEl = h('span', { class: 'muted' });
        const genBtn = h('button', { type: 'button', class: 'btn primary' }, '선택한 항목으로 알림 만들기');
        const refresh = () => {
          const n = checks.filter((c) => c.checked && !c.disabled).length;
          countEl.textContent = `선택 ${n}건`;
          genBtn.disabled = n === 0;
        };
        checks.forEach((c) => c.addEventListener('change', refresh));
        const all = h('input', { type: 'checkbox', checked: true, 'aria-label': '전체 선택',
          onchange: (e) => { checks.forEach((c) => { if (!c.disabled) c.checked = e.target.checked; }); refresh(); } });
        genBtn.addEventListener('click', guard(async () => {
          const keys = items.filter((it, i) => checks[i].checked && !checks[i].disabled).map((it) => it.key);
          const res = await api('POST', '/api/notifications/generate', { ...params, keys });
          toast(`${res.created}건의 알림을 만들었습니다.${res.skipped ? ` (제외 ${res.skipped}건)` : ''}`);
          historyStatus = '대기';
          setMode('history');
        }));
        resultEl.replaceChildren(
          h('div', { class: 'toolbar' }, h('label', { class: 'inline' }, all, '전체 선택'), countEl, h('span', { class: 'spacer' }), genBtn),
          ...items.map((it, i) => h('section', { class: 'card notice' },
            h('div', { class: 'notice-head' }, checks[i], h('strong', {}, it.title), h('span', { class: 'muted' }, it.detail),
              it.exists && h('span', { class: 'badge' }, '이미 생성됨')),
            h('div', { class: 'hint' }, it.recipients.length ? `수신: ${recipientsText(it.recipients)}` : ''),
            it.warnings.map((w) => h('p', { class: 'warn' }, w)),
            h('pre', { class: 'msg' }, it.message))));
        refresh();
      }

      typeSel.addEventListener('change', sync);
      container.append(h('div', { class: 'toolbar' }, typeSel, dateWrap, classWrap, fromWrap, btn('대상 불러오기', guard(load), 'primary')),
        h('p', { class: 'hint' }, '문구는 자동으로 만들어집니다. 알림을 만든 뒤 이력 화면에서 문구를 복사해 직접 발송하고 "발송 완료"로 처리하십시오.'),
        resultEl);
      guard(async () => {
        classes = (await api('GET', '/api/class-options')).classes.filter((c) => c.editable);
        sync();
      })();
    }

    // ---- 발송 대기·이력 ----
    function historyPane(container) {
      const statusSel = h('select', { 'aria-label': '상태' }, [['', '전체 상태'], ['대기', '대기'], ['발송완료', '발송완료'], ['실패', '실패']]
        .map(([v, t]) => h('option', { value: v }, t)));
      const typeSel = h('select', { 'aria-label': '종류' }, [h('option', { value: '' }, '전체 종류')]
        .concat(NOTIFY_TYPES.map(([v, t]) => h('option', { value: v }, t))));
      const search = h('input', { type: 'search', placeholder: '이름·내용 검색', 'aria-label': '검색' });
      const countEl = h('p', { class: 'totals' });
      const listEl = h('div', {});
      statusSel.value = historyStatus;
      let timer = null;

      async function load() {
        const qs = new URLSearchParams();
        if (statusSel.value) qs.set('status', statusSel.value);
        if (typeSel.value) qs.set('type', typeSel.value);
        if (search.value.trim()) qs.set('q', search.value.trim());
        const { notifications, counts } = await api('GET', '/api/notifications?' + qs.toString());
        countEl.textContent = `대기 ${counts['대기']}건 · 발송완료 ${counts['발송완료']}건 · 실패 ${counts['실패']}건`;
        listEl.replaceChildren(...(notifications.length
          ? notifications.map(noticeCard) : [card('알림', h('p', { class: 'empty' }, '알림 이력이 없습니다.'))]));
      }

      function noticeCard(n) {
        const phones = n.recipients.map((r) => r.phone).join(', ');
        const acts = [btn('문구 복사', guard(() => copyText(n.body)), 'small')];
        if (phones) acts.push(btn('번호 복사', guard(() => copyText(phones)), 'small'));
        if (n.status !== '발송완료') acts.push(btn('발송 완료', guard(() => setStatus(n, '발송완료')), 'small primary'));
        if (n.status === '대기') acts.push(btn('실패 처리', guard(() => failModal(n)), 'small'));
        if (n.status !== '대기') acts.push(btn('대기로 되돌리기', guard(() => setStatus(n, '대기')), 'small'));
        if (n.status !== '발송완료') {
          acts.push(btn('문구 수정', guard(() => editBody(n)), 'small'), btn('삭제', guard(() => remove(n)), 'small danger'));
        }
        return h('section', { class: 'card notice' },
          h('div', { class: 'notice-head' }, h('span', { class: 'badge' }, n.type),
            h('span', { class: n.status === '발송완료' ? 'badge' : 'badge alert' }, n.status), h('strong', {}, n.subject)),
          h('div', { class: 'hint' }, `수신: ${n.recipients.length ? recipientsText(n.recipients) : '-'} · 채널 ${n.channel} · ${n.created_by || '-'} · ${n.created_at}${n.sent_at ? ` · 발송 ${n.sent_at}` : ''}`),
          n.error && h('p', { class: 'warn' }, `실패 사유: ${n.error}`),
          h('pre', { class: 'msg' }, n.body),
          h('div', { class: 'actions' }, acts));
      }

      async function setStatus(n, status, error) {
        await api('PUT', `/api/notifications/${n.id}/status`, { status, error: error || '' });
        await load();
      }

      async function failModal(n) {
        const ok = await formModal({
          title: '실패 처리', fields: [{ key: 'error', label: '사유', maxlength: 200, hint: '예: 연락 안 됨, 번호 변경' }],
          onSubmit: (v) => api('PUT', `/api/notifications/${n.id}/status`, { status: '실패', error: v.error }),
        });
        if (ok) await load();
      }

      async function editBody(n) {
        const ok = await formModal({
          title: '문구 수정', fields: [{ key: 'body', label: '문구', kind: 'textarea', rows: 8, maxlength: 1000 }], initial: { body: n.body },
          onSubmit: (v) => api('PUT', `/api/notifications/${n.id}/body`, v),
        });
        if (ok) await load();
      }

      async function remove(n) {
        if (!(await confirmModal(`'${n.subject}' 알림을 삭제하시겠습니까?`, '삭제'))) return;
        await api('DELETE', `/api/notifications/${n.id}`);
        await load();
      }

      [statusSel, typeSel].forEach((el) => el.addEventListener('change', guard(load)));
      search.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(guard(load), 250); });
      container.append(h('div', { class: 'toolbar' }, statusSel, typeSel, search), countEl, listEl);
      guard(load)();
    }

    // ---- 문구 설정 (원장) ----
    function templatePane(container) {
      const holder = h('div', {});
      async function load() {
        const { templates } = await api('GET', '/api/notification-templates');
        holder.replaceChildren(...NOTIFY_TYPES.map(([kind, label]) => {
          const t = templates[kind];
          const area = h('textarea', { rows: 6, maxlength: 1000, 'aria-label': `${label} 문구`, value: t.body });
          return card(`${label} 문구${t.is_default ? ' (기본)' : ' (수정됨)'}`,
            h('div', { class: 'memo' }, area),
            h('p', { class: 'hint' }, `사용 가능한 항목: ${t.placeholders.map((p) => `{${p}}`).join(' ')} — 줄바꿈은 그대로 반영됩니다.`),
            actions(btn('저장', guard(async () => {
              await api('PUT', '/api/notification-templates', { type: kind, body: area.value });
              toast('저장했습니다.');
              await load();
            }), 'primary'), btn('기본 문구로 복원', guard(async () => {
              await api('PUT', '/api/notification-templates', { type: kind, body: '' });
              toast('기본 문구로 복원했습니다.');
              await load();
            }))));
        }));
      }
      container.append(holder);
      guard(load)();
    }

    root.append(seg, body);
    setMode('create');
  }

  // ------------------------------------------------------------------ 수정 이력 (원장)
  function viewHistory(root) {
    let rows = [];
    const catSel = h('select', { 'aria-label': '분류' }, [h('option', { value: '' }, '전체 분류')]);
    const userSel = h('select', { 'aria-label': '사용자' }, [h('option', { value: '' }, '전체 사용자')]);
    const holder = h('div', {});

    async function load(more) {
      const qs = new URLSearchParams({ limit: '100' });
      if (catSel.value) qs.set('category', catSel.value);
      if (userSel.value) qs.set('user', userSel.value);
      if (more && rows.length) qs.set('before', String(rows[rows.length - 1].id));
      const res = await api('GET', '/api/history?' + qs.toString());
      rows = more ? rows.concat(res.rows) : res.rows;
      if (catSel.options.length === 1) res.categories.forEach((c) => catSel.append(h('option', { value: c }, c)));
      holder.replaceChildren(card('수정 이력',
        h('p', { class: 'hint' }, '누가 언제 무엇을 바꿨는지 기록합니다. 개인정보·메모의 내용은 기록하지 않습니다.'),
        table(['일시', '사용자', '동작', '대상', '내용'], rows.map((r) => [r.at, r.user, r.action, r.target, r.detail]), '이력이 없습니다.'),
        res.has_more && actions(btn('더 보기', guard(() => load(true))))));
    }

    [catSel, userSel].forEach((el) => el.addEventListener('change', guard(() => load(false))));
    root.append(h('div', { class: 'toolbar' }, catSel, userSel), holder);
    guard(async () => {
      const { users } = await api('GET', '/api/users');
      users.forEach((u) => userSel.append(h('option', { value: String(u.id) }, u.name)));
      await load(false);
    })();
  }

  // ------------------------------------------------------------------ 시작
  (async () => {
    try {
      const s = await api('GET', '/api/state');
      state.lockMinutes = s.lock_minutes;
      if (s.user) { state.user = s.user; renderApp(); } else { await showLogin(); }
    } catch (e) {
      $app.replaceChildren(h('p', { class: 'fatal' }, e.message));
    }
  })();
})();
