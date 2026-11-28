/* Synphly run report: theme, sortable/filterable tables, gallery filters, lightbox, auto-refresh while running. */
(function () {
  'use strict';
  var root = document.documentElement;

  // ---- theme (auto -> dark -> light), remembered per viewer when storage is available
  function store(k, v) { try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch (e) { return null; } }
  var theme = store('synphly-theme');
  if (theme === 'dark' || theme === 'light') root.setAttribute('data-theme', theme);
  var tbtn = document.getElementById('theme');
  function label() { var t = root.getAttribute('data-theme') || 'auto'; tbtn.textContent = t === 'dark' ? '☾ dark' : t === 'light' ? '☀ light' : '◐ auto'; }
  if (tbtn) {
    label();
    tbtn.addEventListener('click', function () {
      var t = root.getAttribute('data-theme') || 'auto';
      var n = t === 'auto' ? 'dark' : t === 'dark' ? 'light' : 'auto';
      if (n === 'auto') root.removeAttribute('data-theme'); else root.setAttribute('data-theme', n);
      store('synphly-theme', n); label();
    });
  }

  // ---- sortable tables
  function cellValue(td) {
    var t = (td.getAttribute('data-v') || td.textContent).trim();
    var n = parseFloat(t.replace(/[%\s,+]/g, ''));
    return isNaN(n) || !/^[-+]?[\d.]/.test(t) ? t.toLowerCase() : n;
  }
  document.querySelectorAll('table.sortable').forEach(function (table) {
    table.querySelectorAll('th').forEach(function (th, i) {
      th.addEventListener('click', function () {
        var asc = !th.classList.contains('sorted-asc');
        table.querySelectorAll('th').forEach(function (h) { h.classList.remove('sorted-asc', 'sorted-desc'); });
        th.classList.add(asc ? 'sorted-asc' : 'sorted-desc');
        var body = table.tBodies[0];
        var rows = Array.prototype.slice.call(body.rows);
        rows.sort(function (a, b) {
          var x = cellValue(a.cells[i] || a), y = cellValue(b.cells[i] || b);
          if (typeof x === typeof y) return (x < y ? -1 : x > y ? 1 : 0) * (asc ? 1 : -1);
          return (typeof x === 'number' ? -1 : 1) * (asc ? 1 : -1);
        });
        rows.forEach(function (r) { body.appendChild(r); });
      });
    });
  });

  // ---- table filter boxes
  document.querySelectorAll('input.tfilter').forEach(function (inp) {
    var table = document.getElementById(inp.getAttribute('data-for'));
    inp.addEventListener('input', function () {
      var q = inp.value.toLowerCase();
      Array.prototype.forEach.call(table.tBodies[0].rows, function (r) {
        r.hidden = q && r.textContent.toLowerCase().indexOf(q) < 0;
      });
    });
  });

  // ---- gallery filters (AND across tag groups)
  document.querySelectorAll('.filters').forEach(function (bar) {
    var gal = document.getElementById(bar.getAttribute('data-for'));
    var state = {};
    function apply() {
      gal.querySelectorAll('figure.plot').forEach(function (f) {
        var show = true;
        Object.keys(state).forEach(function (k) { if (state[k] && f.getAttribute('data-' + k) !== state[k]) show = false; });
        f.hidden = !show;
      });
    }
    bar.querySelectorAll('.grp').forEach(function (g) {
      var key = g.getAttribute('data-key');
      g.querySelectorAll('button').forEach(function (b) {
        b.addEventListener('click', function () {
          g.querySelectorAll('button').forEach(function (x) { x.classList.remove('on'); });
          b.classList.add('on'); state[key] = b.getAttribute('data-v'); apply();
        });
      });
      var sel = g.querySelector('select');
      if (sel) sel.addEventListener('change', function () { state[key] = sel.value; apply(); });
    });
  });

  // ---- lightbox
  var lb = document.getElementById('lightbox');
  var lbImg = lb.querySelector('img'), lbCap = lb.querySelector('.cap');
  var items = [], pos = 0;
  function show(i) {
    pos = (i + items.length) % items.length;
    var a = items[pos];
    lbImg.src = a.getAttribute('href');
    var html = a.getAttribute('data-caption') || '';
    lbCap.textContent = html;
    var open = document.createElement('a'); open.href = a.getAttribute('href'); open.target = '_blank'; open.textContent = 'open';
    lbCap.appendChild(open);
    if (a.getAttribute('data-pdf')) { var p = document.createElement('a'); p.href = a.getAttribute('data-pdf'); p.target = '_blank'; p.textContent = 'pdf'; lbCap.appendChild(p); }
  }
  document.addEventListener('click', function (e) {
    var a = e.target.closest && e.target.closest('a.zoom');
    if (!a) return;
    e.preventDefault();
    var gal = a.closest('.gallery');
    items = Array.prototype.filter.call(gal.querySelectorAll('a.zoom'), function (x) { return !x.closest('figure').hidden; });
    lb.hidden = false; show(items.indexOf(a));
  });
  function close() { lb.hidden = true; lbImg.removeAttribute('src'); }
  lb.querySelector('.close').addEventListener('click', close);
  lb.querySelector('.prev').addEventListener('click', function () { show(pos - 1); });
  lb.querySelector('.next').addEventListener('click', function () { show(pos + 1); });
  lb.addEventListener('click', function (e) { if (e.target === lb) close(); });
  document.addEventListener('keydown', function (e) {
    if (lb.hidden) return;
    if (e.key === 'Escape') close(); else if (e.key === 'ArrowLeft') show(pos - 1); else if (e.key === 'ArrowRight') show(pos + 1);
  });

  // ---- "show more" in long galleries
  document.querySelectorAll('button.more').forEach(function (b) {
    b.addEventListener('click', function () {
      document.getElementById(b.getAttribute('data-for')).querySelectorAll('figure.extra').forEach(function (f) { f.classList.remove('extra'); f.hidden = false; });
      b.remove();
    });
  });

  // ---- expand / collapse all
  document.querySelectorAll('[data-details]').forEach(function (b) {
    b.addEventListener('click', function () {
      var open = b.getAttribute('data-details') === 'open';
      document.querySelectorAll('main details').forEach(function (d) { d.open = open; });
    });
  });

  // ---- active section in the navigation
  var links = {};
  document.querySelectorAll('nav.side a[href^="#"]').forEach(function (a) { links[a.getAttribute('href').slice(1)] = a; });
  if ('IntersectionObserver' in window) {
    var obs = new IntersectionObserver(function (entries) {
      entries.forEach(function (en) {
        if (en.isIntersecting && links[en.target.id]) {
          Object.keys(links).forEach(function (k) { links[k].classList.remove('active'); });
          links[en.target.id].classList.add('active');
        }
      });
    }, { rootMargin: '-80px 0px -70% 0px' });
    document.querySelectorAll('main section[id]').forEach(function (s) { obs.observe(s); });
  }

  // ---- follow a running pipeline
  if (document.body.getAttribute('data-status') === 'running') {
    setTimeout(function () { location.reload(); }, 60000);
  }
})();
