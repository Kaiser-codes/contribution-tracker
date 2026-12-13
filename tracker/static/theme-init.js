// Runs before first paint (blocking script in <head>): applies the saved
// theme, or the system's preference on first visit, with no flash.
try {
  const stored = localStorage.getItem('ct-theme');
  if (stored === 'dark' || stored === 'light') {
    document.documentElement.dataset.theme = stored;
  } else if (window.matchMedia('(prefers-color-scheme: dark)').matches) {
    document.documentElement.dataset.theme = 'dark';
  }
} catch { /* private mode: default light */ }
