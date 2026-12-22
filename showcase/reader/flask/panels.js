// `cbe site` panels: the site contents (left) and the calls rail (right) fold and open; the
// choice is kept in localStorage. Open by default: contents on a landscape screen wider than
// 760 px. Closed by default: the rail, and the contents on a portrait screen (a phone, or a
// tablet held upright) or one 760 px wide or less; its button opens it. A folded screen keeps
// its own choice for the contents, so a choice made on the desktop does not open the contents on
// the phone. Runs in <head> so a folded panel never flashes open; turning the screen re-applies
// the choice of the new shape.
(function () {
  var doc = document.documentElement;
  var FOLDED = '(orientation: portrait), (max-width: 760px)';
  var query = window.matchMedia ? window.matchMedia(FOLDED) : null;
  var folded = !!(query && query.matches);
  function key(p) { return p === 'left' ? (folded ? 'cbe-site-left-narrow' : 'cbe-site-left') : 'cbe-site-right'; }
  function openByDefault(p) { return p === 'left' ? !folded : false; }
  function read(p) {
    try { var v = localStorage.getItem(key(p)); return v === null ? openByDefault(p) : v === 'open'; }
    catch (e) { return openByDefault(p); }
  }
  function apply(p, open) {
    doc.classList.toggle('pf-' + p + '-closed', !open);
    var b = document.querySelector('[data-panel="' + p + '"]');
    if (b) b.setAttribute('aria-expanded', String(open));
  }
  apply('left', read('left'));
  apply('right', read('right'));
  if (query) {
    var follow = function () { folded = query.matches; apply('left', read('left')); };
    if (query.addEventListener) query.addEventListener('change', follow);
    else if (query.addListener) query.addListener(follow);
  }
  document.addEventListener('DOMContentLoaded', function () {
    ['left', 'right'].forEach(function (p) {
      var b = document.querySelector('[data-panel="' + p + '"]');
      if (!b) return;
      apply(p, read(p));
      b.addEventListener('click', function () {
        var open = doc.classList.contains('pf-' + p + '-closed');
        apply(p, open);
        try { localStorage.setItem(key(p), open ? 'open' : 'closed'); } catch (e) {}
      });
    });
  });
})();
