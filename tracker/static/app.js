// Small enhancements. Permissions and validation are always enforced on the server.
const token = document.querySelector('meta[name="csrf-token"]').content;

// Show/hide password toggles (eye icons next to password fields).
document.querySelectorAll('button[data-password-toggle]').forEach(btn =>
  btn.addEventListener('click', event => {
    event.preventDefault();   // the button sits inside a <label>; stop label activation too
    const input = btn.parentElement.querySelector('input');
    if (!input) return;
    const show = input.type === 'password';
    input.type = show ? 'text' : 'password';
    btn.setAttribute('aria-pressed', String(show));
    const label = show ? 'Hide password' : 'Show password';
    btn.setAttribute('aria-label', label);
    btn.title = label;
    input.focus();
  }));

// Instant filters: selects/date pickers apply on change, search fields debounce.
document.querySelectorAll('form[data-auto-filter]').forEach(form => {
  form.querySelectorAll('select, input[type="date"]').forEach(field =>
    field.addEventListener('change', () => form.requestSubmit()));
  const search = form.querySelector('input[name="q"]');
  if (search) {
    let timer = null;
    search.addEventListener('input', () => {
      clearTimeout(timer);
      timer = setTimeout(() => form.requestSubmit(), 500);
    });
  }
});

// One shared status toast (the usual autosave pattern): a toggle flips it
// from "Saving…" to the specific outcome in place, rather than stacking a
// new alert for every step. Sticky while a save is in flight; timed
// dismissal once it settles (errors stay up longer so they can be read).
let statusTimer = null;
function notify(text, kind = 'success', sticky = false) {
  const stack = document.getElementById('toasts') || document.getElementById('messages') || document.body;
  let note = stack.querySelector('.status-toast');
  if (!note) {
    note = document.createElement('p');
    note.className = 'flash toast status-toast';
    note.setAttribute('role', 'status');
    const icon = document.createElement('span');
    icon.className = 'toast-icon';
    icon.setAttribute('aria-hidden', 'true');
    const message = document.createElement('span');
    message.className = 'toast-text';
    note.append(icon, message);
    stack.append(note);
  }
  clearTimeout(statusTimer);
  note.className = `flash toast status-toast ${kind}`;
  note.querySelector('.toast-text').textContent = text;   // textContent: never interpreted as HTML
  if (!sticky) {
    statusTimer = setTimeout(() => {
      note.classList.add('leaving');
      setTimeout(() => note.remove(), 260);
    }, kind === 'error' ? 5200 : 2800);
  }
  return note;
}

// Completion checkboxes save immediately and report success or failure.
let latestSave = 0;
document.querySelectorAll('input.toggle').forEach(box => box.addEventListener('change', async () => {
  const completed = box.checked;
  const saveId = ++latestSave;       // only the newest change owns the status toast
  box.disabled = true;
  notify('Saving…', 'saving', true);
  try {
    const response = await fetch(box.dataset.url, {
      method: 'POST',
      headers: { 'X-CSRF-Token': token, 'X-Requested-With': 'fetch' },
      body: new URLSearchParams({ completed: completed ? '1' : '0' }),
    });
    const data = await response.json().catch(() => ({}));
    if (!data.ok) throw new Error(data.error || 'Please try again.');
    const badge = box.closest('tr').querySelector('.badge.status');
    if (badge && data.status) { badge.className = `badge status ${data.status}`; badge.textContent = data.label; }
    if (saveId === latestSave)
      notify(completed ? 'Marked as completed.' : 'Marked as not completed.', 'success');
    if ('reload' in box.dataset) location.reload();
  } catch (error) {
    box.checked = !completed;        // show the real, unchanged state
    if (saveId === latestSave)
      notify(`Couldn't save: ${error.message}`, 'error');
  } finally {
    box.disabled = false;
  }
}));

// In-page confirmation modal for every form[data-confirm] (sign out, deletes,
// promote, link, project lifecycle, …). Native browser prompts are not used.
const confirmModal = document.getElementById('confirm-modal');
if (confirmModal) {
  const confirmTitle = document.getElementById('confirm-title');
  const confirmDesc = document.getElementById('confirm-desc');
  const confirmCancel = document.getElementById('confirm-cancel');
  const confirmOk = document.getElementById('confirm-ok');
  let pendingForm = null, pendingSubmitter = null;
  const closeConfirm = () => {
    confirmModal.hidden = true;
    document.removeEventListener('keydown', onConfirmKey, true);
    (pendingSubmitter || pendingForm?.querySelector('button'))?.focus();
    pendingForm = pendingSubmitter = null;
  };
  const onConfirmKey = event => {
    if (event.key === 'Escape') { event.preventDefault(); closeConfirm(); }
    if (event.key === 'Tab') {
      const focusables = [confirmCancel, confirmOk];
      const index = focusables.indexOf(document.activeElement);
      if (event.shiftKey && index <= 0) { event.preventDefault(); confirmOk.focus(); }
      else if (!event.shiftKey && index === focusables.length - 1) { event.preventDefault(); confirmCancel.focus(); }
    }
  };
  document.querySelectorAll('form[data-confirm]').forEach(form => {
    form.addEventListener('submit', event => {
      if (form.dataset.confirmed === '1') return;   // user already confirmed in the modal
      event.preventDefault();
      pendingForm = form;
      pendingSubmitter = event.submitter || null;
      confirmTitle.textContent = form.dataset.confirmTitle || 'Please confirm';
      confirmDesc.textContent = form.dataset.confirm;
      confirmOk.textContent = form.dataset.confirmLabel
        || pendingSubmitter?.textContent.trim() || 'Confirm';
      confirmModal.hidden = false;
      document.addEventListener('keydown', onConfirmKey, true);
      confirmCancel.focus();
    });
  });
  confirmCancel.addEventListener('click', closeConfirm);
  confirmOk.addEventListener('click', () => {
    const form = pendingForm, submitter = pendingSubmitter;
    if (!form) return;
    confirmModal.hidden = true;
    document.removeEventListener('keydown', onConfirmKey, true);
    form.dataset.confirmed = '1';
    form.requestSubmit(submitter || undefined);   // resubmits with the clicked button's value
  });
  confirmModal.addEventListener('click', event => { if (event.target === confirmModal) closeConfirm(); });
}

document.querySelectorAll('select.switcher').forEach(select =>
  select.addEventListener('change', () => { location.href = select.value; }));

document.querySelectorAll('select.who').forEach(select => select.addEventListener('change', () => {
  const fields = select.form.querySelector('.new-person');
  fields.hidden = fields.disabled = Boolean(select.value);
}));

const menu = document.querySelector('button.menu');
if (menu) menu.addEventListener('click', () => {
  const open = menu.closest('nav').classList.toggle('open');
  menu.setAttribute('aria-expanded', open);
});

// Click or press Enter on a column heading to sort.
document.querySelectorAll('table.sortable').forEach(table => {
  table.querySelectorAll('th').forEach((heading, column) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'sort';
    button.textContent = heading.textContent;
    heading.replaceChildren(button);
    button.addEventListener('click', () => {
      const ascending = heading.getAttribute('aria-sort') !== 'ascending';
      table.querySelectorAll('th').forEach(h => h.removeAttribute('aria-sort'));
      heading.setAttribute('aria-sort', ascending ? 'ascending' : 'descending');
      const value = row => {
        const box = row.cells[column].querySelector('input[type=checkbox]');
        return box ? String(Number(box.checked)) : row.cells[column].textContent.trim();
      };
      const rows = [...table.tBodies[0].rows].sort((a, b) =>
        value(a).localeCompare(value(b), undefined, { numeric: true }) * (ascending ? 1 : -1));
      table.tBodies[0].append(...rows);
    });
  });
});

// (Sign-out uses the generic in-page confirmation modal above.)

// Dark/light theme toggle (presentation only; initial state set pre-paint by theme-init.js).
const themeToggles = document.querySelectorAll('button.theme-toggle');
if (themeToggles.length) {
  const syncThemeButtons = () => {
    const dark = document.documentElement.dataset.theme === 'dark';
    themeToggles.forEach(btn => {
      btn.setAttribute('aria-pressed', String(dark));
      const label = dark ? 'Switch to light mode' : 'Switch to dark mode';
      btn.setAttribute('aria-label', label);
      btn.title = label;
      const text = btn.querySelector('.theme-label');
      if (text) text.textContent = dark ? 'Light mode' : 'Dark mode';
    });
  };
  syncThemeButtons();
  themeToggles.forEach(btn => btn.addEventListener('click', () => {
    const dark = document.documentElement.dataset.theme !== 'dark';
    document.documentElement.classList.add('theme-transition');
    setTimeout(() => document.documentElement.classList.remove('theme-transition'), 350);
    document.documentElement.dataset.theme = dark ? 'dark' : 'light';
    try { localStorage.setItem('ct-theme', dark ? 'dark' : 'light'); } catch { /* ignore */ }
    syncThemeButtons();
  }));
}

// Notifications bell panel (pending submissions with inline review actions).
const notificationsWrap = document.querySelector('[data-notifications]');
if (notificationsWrap) {
  const bellBtn = notificationsWrap.querySelector('.notification-btn');
  const panel = document.getElementById('notification-panel');
  const closePanel = () => { panel.hidden = true; bellBtn.setAttribute('aria-expanded', 'false'); bellBtn.focus(); };
  panel.querySelector('.notification-close')?.addEventListener('click', closePanel);
  const positionPanel = () => {
    if (window.matchMedia('(max-width: 800px)').matches) {   // CSS bottom-sheet layout
      panel.style.left = panel.style.top = panel.style.bottom = '';
      return;
    }
    const r = bellBtn.getBoundingClientRect();
    const w = panel.offsetWidth || 340, h = panel.offsetHeight;
    let left = r.right + 10;
    if (left + w > window.innerWidth - 12) left = Math.max(12, window.innerWidth - w - 12);
    panel.style.left = left + 'px';
    panel.style.top = Math.min(Math.max(12, r.top), Math.max(12, window.innerHeight - h - 12)) + 'px';
    panel.style.bottom = 'auto';
  };
  bellBtn.addEventListener('click', () => {
    panel.hidden = !panel.hidden;
    bellBtn.setAttribute('aria-expanded', String(!panel.hidden));
    if (!panel.hidden) {
      positionPanel();
      requestAnimationFrame(positionPanel);
      setTimeout(positionPanel, 320);   // settle after any sidebar width transition
    }
  });
  document.addEventListener('click', event => {
    if (!panel.hidden && !notificationsWrap.contains(event.target) && !panel.contains(event.target)) {
      panel.hidden = true;
      bellBtn.setAttribute('aria-expanded', 'false');
    }
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !panel.hidden) { event.preventDefault(); closePanel(); }
  });
  window.addEventListener('resize', () => { if (!panel.hidden) positionPanel(); });
}

// Sidebar collapse (presentation only; remembered locally, never sent to the server).
// The initial state is applied pre-paint by sidebar-init.js (<html class>); here we
// only sync the button's aria state and handle clicks.
const collapseBtn = document.querySelector('button.collapse-btn');
if (collapseBtn) {
  const syncCollapseBtn = collapsed => {
    collapseBtn.setAttribute('aria-expanded', String(!collapsed));
    const label = collapsed ? 'Expand sidebar' : 'Collapse sidebar';
    collapseBtn.setAttribute('aria-label', label);
    collapseBtn.title = label;
  };
  syncCollapseBtn(document.documentElement.classList.contains('collapsed'));
  collapseBtn.addEventListener('click', () => {
    const collapsed = !document.documentElement.classList.contains('collapsed');
    document.documentElement.classList.toggle('collapsed', collapsed);
    syncCollapseBtn(collapsed);
    try { localStorage.setItem('ct-sidebar-collapsed', collapsed ? '1' : '0'); } catch { /* ignore */ }
  });
}
