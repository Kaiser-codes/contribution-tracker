// Runs before first paint (blocking script in <head>) so a collapsed sidebar
// is correct from the first frame — no expanded-then-shrunk flash on navigation.
document.documentElement.classList.add('js');
try {
  if (localStorage.getItem('ct-sidebar-collapsed') === '1') {
    document.documentElement.classList.add('collapsed');
  }
} catch { /* private mode: default expanded */ }
