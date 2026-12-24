// `cbe site` old addresses, on the site of an updated run. When the #anchor in the address is not on
// this page, go to the page that has it: its row in search-index.js (window.CBE_SITE_INDEX), or, for a
// unit that was regrouped, moved-symbols.js (window.CBE_SITE_MOVED: {old anchor: href}). A page that is
// gone holds a link to its successor (#pf-moved-to), used when the anchor says nothing better.
(function () {
  var root = document.body.getAttribute('data-root') || '';
  function find(anchor) {
    var rows = window.CBE_SITE_INDEX || [], end = '#' + anchor;
    for (var i = 0; i < rows.length; i++) if (rows[i][2].slice(-end.length) === end) return root + rows[i][2];
    var moved = window.CBE_SITE_MOVED || {};
    return Object.prototype.hasOwnProperty.call(moved, anchor) ? root + moved[anchor] : null;
  }
  function say(href) {
    var main = document.querySelector('main');
    if (!main) return;
    var p = document.createElement('p'), a = document.createElement('a');
    p.className = 'pf-moved'; p.textContent = 'This part moved: ';
    a.href = href; a.textContent = 'open its new place';
    p.appendChild(a); main.insertBefore(p, main.firstChild);
  }
  function go() {
    var anchor = location.hash.slice(1), page = document.getElementById('pf-moved-to');
    if (anchor && document.getElementById(anchor)) return;
    var href = (anchor && find(anchor)) || (page && page.getAttribute('href'));
    if (!href) return;
    if (!page) say(href);
    location.replace(href);
  }
  go();
  window.addEventListener('hashchange', go);
})();
