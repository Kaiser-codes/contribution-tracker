// Small enhancements. Permissions and validation are always enforced on the server.
const token = document.querySelector('meta[name="csrf-token"]').content;

function notify(text, kind) {
  const note = document.createElement('p');
  note.className = `flash ${kind} toast`;
  note.textContent = text;               // textContent: never interpreted as HTML
  document.getElementById('messages').append(note);
  setTimeout(() => note.remove(), 4000);
}

// Completion checkboxes save immediately and report success or failure.
document.querySelectorAll('input.toggle').forEach(box => box.addEventListener('change', async () => {
  box.disabled = true;
  notify('Saving…', 'warn');
  try {
    const response = await fetch(box.dataset.url, {
      method: 'POST',
      headers: { 'X-CSRF-Token': token, 'X-Requested-With': 'fetch' },
      body: new URLSearchParams({ completed: box.checked ? '1' : '0' }),
    });
    const data = await response.json();
    if (!data.ok) throw new Error(data.error);
    const badge = box.closest('tr').querySelector('.badge.status');
    if (badge && data.status) { badge.className = `badge status ${data.status}`; badge.textContent = data.label; }
    notify('Saved.', 'success');
    if ('reload' in box.dataset) location.reload();
  } catch (error) {
    box.checked = !box.checked;          // show the real, unchanged state
    notify(`Not saved: ${error.message}`, 'error');
  } finally {
    box.disabled = false;
  }
}));

document.querySelectorAll('form[data-confirm]').forEach(form =>
  form.addEventListener('submit', event => { if (!confirm(form.dataset.confirm)) event.preventDefault(); }));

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

// Sign-out confirmation: in-page modal instead of the browser's native prompt.
const signoutForm = document.getElementById('signout-form');
const signoutModal = document.getElementById('signout-modal');
if (signoutForm && signoutModal) {
  const cancelBtn = document.getElementById('signout-cancel');
  const confirmBtn = document.getElementById('signout-confirm');
  const triggerBtn = signoutForm.querySelector('button');
  const closeModal = () => {
    signoutModal.hidden = true;
    document.removeEventListener('keydown', onKeyDown, true);
    triggerBtn?.focus();
  };
  const onKeyDown = event => {
    if (event.key === 'Escape') { event.preventDefault(); closeModal(); }
    if (event.key === 'Tab') {
      const focusables = [cancelBtn, confirmBtn];
      const index = focusables.indexOf(document.activeElement);
      if (event.shiftKey && index <= 0) { event.preventDefault(); confirmBtn.focus(); }
      else if (!event.shiftKey && index === focusables.length - 1) { event.preventDefault(); cancelBtn.focus(); }
    }
  };
  signoutForm.addEventListener('submit', event => {
    event.preventDefault();
    signoutModal.hidden = false;
    document.addEventListener('keydown', onKeyDown, true);
    cancelBtn.focus();
  });
  cancelBtn.addEventListener('click', closeModal);
  confirmBtn.addEventListener('click', () => {
    signoutModal.hidden = true;
    document.removeEventListener('keydown', onKeyDown, true);
    signoutForm.submit();   // native submit(): bypasses this handler, logs out for real
  });
  signoutModal.addEventListener('click', event => { if (event.target === signoutModal) closeModal(); });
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
