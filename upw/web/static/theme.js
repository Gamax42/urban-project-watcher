/* Apply the saved light/dark choice before the page paints (no flash). Loaded in <head>. */
(function () {
  var saved = null;
  try { saved = localStorage.getItem('upw-theme'); } catch (e) {}
  var root = document.documentElement;
  root.classList.add('js');
  if (saved) { root.setAttribute('data-theme', saved); }
  var dark = saved ? saved === 'dark' : window.matchMedia('(prefers-color-scheme: dark)').matches;
  root.setAttribute('data-theme-effective', dark ? 'dark' : 'light');
})();
