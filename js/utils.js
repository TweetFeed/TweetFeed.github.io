/**
 * TweetFeed shared utilities
 * Consolidates CSV parsing, HTML escaping, clipboard, CSV export, and number helpers
 * previously duplicated across 8+ HTML pages.
 */
(function(window) {
  'use strict';

  // ─── HTML escaping (XSS prevention) ────────────────────────────────────────
  function escapeHtml(str) {
    if (str === null || str === undefined) return '';
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  // ─── CSV parser (RFC 4180 compliant) ───────────────────────────────────────
  // Handles quoted fields, commas inside quoted fields, escaped quotes (""),
  // CRLF/LF line endings. Returns array of arrays (rows of fields).
  function parseCSV(text) {
    // Fast path for quote-free input (week.csv has none): without a quote no field
    // can hide a comma or span lines, so a line split plus split(',') yields the same
    // rows as the char loop below, several times faster on ~4,900 rows. Blank lines
    // are dropped exactly like there. Anything with a quote falls through unchanged.
    if (text.indexOf('"') === -1) {
      var lines = text.split(/\r\n|\n|\r/);
      var fast = [];
      for (var k = 0; k < lines.length; k++) {
        if (lines[k] !== '') fast.push(lines[k].split(','));
      }
      return fast;
    }

    var rows = [];
    var row = [];
    var field = '';
    var inQuotes = false;
    var i = 0;
    var len = text.length;

    while (i < len) {
      var c = text.charAt(i);

      if (inQuotes) {
        if (c === '"') {
          if (text.charAt(i + 1) === '"') {
            // Escaped quote inside quoted field
            field += '"';
            i += 2;
            continue;
          }
          // End of quoted field
          inQuotes = false;
          i++;
          continue;
        }
        field += c;
        i++;
        continue;
      }

      if (c === '"' && field === '') {
        inQuotes = true;
        i++;
        continue;
      }
      if (c === ',') {
        row.push(field);
        field = '';
        i++;
        continue;
      }
      if (c === '\n' || c === '\r') {
        row.push(field);
        field = '';
        // Only push non-empty rows (ignore trailing empty lines)
        if (row.length > 1 || (row.length === 1 && row[0] !== '')) {
          rows.push(row);
        }
        row = [];
        if (c === '\r' && text.charAt(i + 1) === '\n') {
          i += 2;
        } else {
          i++;
        }
        continue;
      }
      field += c;
      i++;
    }

    // Handle last field/row if no trailing newline
    if (field !== '' || row.length > 0) {
      row.push(field);
      if (row.length > 1 || (row.length === 1 && row[0] !== '')) {
        rows.push(row);
      }
    }

    return rows;
  }

  // ─── Copy to clipboard (safe, via data-copy attr + event delegation) ───────
  // HTML should use: <i class="tf-copy" data-copy="VALUE">...</i>
  // VALUE must be HTML-escaped by the caller with escapeHtml()
  function copyToClipboard(text, $trigger) {
    var done = function(success) {
      if ($trigger && $trigger.length && success) {
        // If the trigger is a FontAwesome copy icon, swap to a green checkmark briefly
        if ($trigger.hasClass('fa-copy') || $trigger.hasClass('far') || $trigger.hasClass('fas')) {
          $trigger.removeClass('far fa-copy').addClass('fas fa-check').css('color', 'green');
          setTimeout(function() {
            $trigger.removeClass('fas fa-check').addClass('far fa-copy').css('color', '');
          }, 1000);
        } else {
          var $feedback = $('<span class="tf-copy-feedback" style="color:green;font-weight:bold;margin-left:4px;"> ✓</span>');
          $trigger.after($feedback);
          setTimeout(function() { $feedback.fadeOut(600, function() { $feedback.remove(); }); }, 800);
        }
      }
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(
        function() { done(true); },
        function() { fallbackCopy(text, done); }
      );
      return;
    }
    fallbackCopy(text, done);
  }

  function fallbackCopy(text, cb) {
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    var ok = false;
    try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
    document.body.removeChild(ta);
    if (cb) cb(ok);
  }

  // ─── CSV export ────────────────────────────────────────────────────────────
  // Escapes values per RFC 4180 (quote if contains comma/quote/newline)
  function escapeCsvField(v) {
    var s = (v === null || v === undefined) ? '' : String(v);
    if (s.indexOf('"') !== -1 || s.indexOf(',') !== -1 || s.indexOf('\n') !== -1 || s.indexOf('\r') !== -1) {
      return '"' + s.replace(/"/g, '""') + '"';
    }
    return s;
  }

  function downloadCSV(filename, rows) {
    var csv = rows.map(function(row) {
      return row.map(escapeCsvField).join(',');
    }).join('\n');
    var blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
    var url = URL.createObjectURL(blob);
    var a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.style.display = 'none';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
    track('export-csv', { file: filename });
  }

  function exportTableToCSV(tableSelector, filename) {
    var $table = $(tableSelector);
    if (!$table.length) return;
    var rows = [];
    $table.find('tr').each(function() {
      var cols = [];
      $(this).find('th,td').each(function() {
        cols.push($(this).text().trim());
      });
      rows.push(cols);
    });
    downloadCSV(filename, rows);
  }

  // ─── Number / date helpers ─────────────────────────────────────────────────
  function addZero(n) {
    return n < 10 ? '0' + n : '' + n;
  }

  function numberFormat(n) {
    return String(n).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  }

  // Replaces date.js Date.parse().toString("MMMM dS, yyyy HH:mm:ss UTC")
  var _months = ['January','February','March','April','May','June',
                 'July','August','September','October','November','December'];
  function _ordinal(d) {
    if (d === 1 || d === 21 || d === 31) return 'st';
    if (d === 2 || d === 22) return 'nd';
    if (d === 3 || d === 23) return 'rd';
    return 'th';
  }
  function formatDateLong(dateStr, parenTime) {
    // Feed timestamps are UTC and arrive as "YYYY-MM-DD HH:MM:SS". That is not
    // an ISO 8601 string (space instead of "T", no zone), so V8 parses it as
    // LOCAL time; the getUTC* readers below then rendered the wrong instant
    // while still appending the literal "UTC". In a UTC+2 browser the first IOC
    // of 2026-08-19 00:52:38 UTC displayed as "August 18th, 2026 22:52:38 UTC" -
    // two hours early and on the previous day. Pin the zone before parsing.
    // Strings that already carry a zone (trailing Z or +HH:MM) are left alone.
    var s = dateStr;
    if (typeof s === 'string') {
      s = s.trim().replace(' ', 'T');
      if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(s)) s += 'Z';
    }
    var d = new Date(s);
    if (isNaN(d.getTime())) return dateStr;
    var day = d.getUTCDate();
    var time = addZero(d.getUTCHours()) + ':' + addZero(d.getUTCMinutes()) + ':' + addZero(d.getUTCSeconds());
    if (parenTime) {
      return _months[d.getUTCMonth()] + ' ' + day + _ordinal(day) + ', ' + d.getUTCFullYear() + ' (' + time + ') UTC';
    }
    return _months[d.getUTCMonth()] + ' ' + day + _ordinal(day) + ', ' + d.getUTCFullYear() + ' ' + time + ' UTC';
  }

  // ─── Load error with Retry (UX 19-12 estados-5) ────────────────────────────
  // One message site-wide. Retry puts every target back as it was (spinner,
  // chart canvas) and runs the same request again; if that fails too, focus
  // lands on the new Retry button. Same look as the /campaigns/ Retry.
  var LOAD_ERROR_HTML = '<p class="text-danger text-center tf-load-error" role="alert" style="padding:1em;">Could not load the data. ' +
    '<button type="button" class="btn btn-sm btn-outline-danger tf-retry">Retry</button></p>';
  function showLoadError(targets, retry, focusRetry) {
    var $t = $(targets);
    if (!$t.length) return;
    $t.each(function() {
      var $el = $(this);
      if ($el.data('tfOrigHtml') === undefined) $el.data('tfOrigHtml', $el.html());
    });
    $t.html(LOAD_ERROR_HTML);
    if (typeof retry !== 'function') {
      $t.find('.tf-retry').remove();
      return;
    }
    $t.find('.tf-retry').one('click', function() {
      $t.each(function() {
        var $el = $(this);
        $el.html($el.data('tfOrigHtml'));
        $el.removeData('tfOrigHtml');
      });
      retry(true);
    });
    if (focusRetry) $t.find('.tf-retry').first().trigger('focus');
  }

  // ─── Details on phones (UX 19-12 tema 2, maqueta B elegida 20-12) ────────────
  // Every tf-live-table row (home, /search/ week table, Feed explorer) gets a
  // Details button next to the researcher; css/table.css shows it below 576px
  // and, on tr.tf-open, the date, type, tags and VirusTotal cells it hides.
  function addDetailButtons(table) {
    var rows = table.tBodies[0] ? table.tBodies[0].rows : [];
    for (var i = 0; i < rows.length; i++) {
      var tr = rows[i];
      if (tr.cells.length < 7 || !tr.cells[1] || tr.cells[1].querySelector('.tf-det-btn')) continue;
      var b = document.createElement('button');
      b.type = 'button';
      b.className = 'tf-det-btn';
      var open = tr.classList.contains('tf-open');
      b.setAttribute('aria-expanded', open ? 'true' : 'false');
      b.innerHTML = 'Details <i class="fas fa-angle-down tf-det-closed" aria-hidden="true"></i><i class="fas fa-angle-up tf-det-opened" aria-hidden="true"></i>';
      tr.cells[1].appendChild(b);
    }
  }
  document.addEventListener('click', function(e) {
    var b = e.target.closest && e.target.closest('.tf-det-btn');
    if (!b) return;
    var tr = b.closest('tr');
    var open = !tr.classList.contains('tf-open');
    tr.classList.toggle('tf-open', open);
    b.setAttribute('aria-expanded', open ? 'true' : 'false');
  });
  document.addEventListener('DOMContentLoaded', function() {
    if (!window.jQuery) return;
    jQuery(document).on('draw.dt', 'table.tf-live-table', function() { addDetailButtons(this); });
    jQuery('table.tf-live-table').each(function() { addDetailButtons(this); });
  });

  // ─── AJAX wrapper with error handling ──────────────────────────────────────
  // Shows the load error (with Retry) in options.errorTarget on failure.
  function safeGet(url, options, isRetry) {
    options = options || {};
    var onSuccess = options.success || function() {};
    var onError = options.error || function(msg) {
      console.error('[TweetFeed] Fetch failed:', url, msg);
      if (options.errorTarget) {
        showLoadError(options.errorTarget, function() { safeGet(url, options, true); }, isRetry);
      }
    };
    // `dataType` is opt-in and matters for one reason: raw.githubusercontent
    // serves .json as text/plain, so jQuery's content-type sniffing hands the
    // callback a STRING. That is the root cause of the bug that left /feeds/
    // months without its counts, and it was papered over with a
    // `typeof x === 'string'` guard duplicated in /feeds/ and /graphs/.
    // Callers fetching JSON pass dataType: 'json'; the CSV callers pass
    // nothing and keep getting text, which is what they want.
    var cfg = {
      url: url,
      type: 'GET',
      timeout: options.timeout || 30000,
      success: onSuccess,
      error: function(xhr, status, err) {
        onError(status + ': ' + (err || 'unknown error'));
      }
    };
    if (options.dataType) cfg.dataType = options.dataType;
    return $.ajax(cfg);
  }

  // ─── DataTable helpers (safe destroy before reinit) ────────────────────────
  function destroyDataTableIfExists(selector) {
    if ($.fn.DataTable && $.fn.DataTable.isDataTable(selector)) {
      $(selector).DataTable().destroy();
      // Clear tbody to prevent duplicate row accumulation
      $(selector).find('tbody').empty();
    }
  }

  // ─── Interval management (prevents memory leaks) ───────────────────────────
  var _intervals = [];
  function trackInterval(id) {
    _intervals.push(id);
    return id;
  }
  function clearTrackedIntervals() {
    _intervals.forEach(function(id) { clearInterval(id); });
    _intervals = [];
  }
  if (typeof window.addEventListener === 'function') {
    window.addEventListener('beforeunload', clearTrackedIntervals);
    window.addEventListener('pagehide', clearTrackedIntervals);
  }

  // ─── Global AJAX error handler ─────────────────────────────────────────────
  // Logs all failed AJAX requests (previously silent, leaving spinners spinning).
  // Individual pages can still add .fail() for page-specific UX.
  function initAjaxErrorHandler() {
    if (typeof $ === 'undefined') return;
    $(document).ajaxError(function(event, xhr, settings, error) {
      console.error('[TweetFeed] AJAX failed:', settings.url, xhr.status, error || xhr.statusText);
    });
  }
  if (typeof $ !== 'undefined') {
    $(initAjaxErrorHandler);
  } else {
    document.addEventListener('DOMContentLoaded', function() {
      if (typeof $ !== 'undefined') initAjaxErrorHandler();
    });
  }

  // ─── Event delegation for copy buttons ─────────────────────────────────────
  // Attach once per page load. Reads value from data-copy attribute.
  function initCopyDelegation() {
    if (typeof $ === 'undefined') return;
    $(document).off('click.tfcopy').on('click.tfcopy', '.tf-copy', function(e) {
      e.preventDefault();
      e.stopPropagation();
      var text = $(this).attr('data-copy') || '';
      if (!text) return;
      // Selector support: if data-copy starts with "#", copy the text
      // content of the referenced element (used on hunt.html command blocks).
      if (text.charAt(0) === '#') {
        var $target = $(text);
        if ($target.length) text = $target.text();
      }
      copyToClipboard(text, $(this));
      track('copy', { path: location.pathname });
    });
    // Keyboard activation (Enter/Space) for the focusable .tf-copy controls.
    $(document).off('keydown.tfcopy').on('keydown.tfcopy', '.tf-copy', function(e) {
      if (e.key === 'Enter' || e.key === ' ' || e.key === 'Spacebar') {
        e.preventDefault();
        $(this).trigger('click.tfcopy');
      }
    });
    // Agent-setup pill: the WHOLE pill copies, and its label confirms in
    // place rather than only flipping a small icon. The pill still nests a
    // .tf-copy icon carrying the same data-copy, so this is a progressive
    // enhancement over the delegation above, never a dependency on it.
    $(document).off('click.tfpill').on('click.tfpill', '[data-copy-pill]', function() {
      var pill = this;
      if (pill.dataset.pillBusy) return;
      copyToClipboard(pill.getAttribute('data-copy-pill'), null);
      track('copy', { path: location.pathname });
      var label = pill.querySelector('[data-pill-label]');
      if (!label) return;
      var previous = label.textContent;
      pill.dataset.pillBusy = '1';
      label.textContent = pill.getAttribute('data-copied-label') || 'Copied';
      pill.classList.add('is-copied');
      setTimeout(function() {
        label.textContent = previous;
        pill.classList.remove('is-copied');
        delete pill.dataset.pillBusy;
      }, 1800);
    });
  }
  if (typeof $ !== 'undefined') {
    $(initCopyDelegation);
    $(initSearchTracking);
  } else {
    // Defer until jQuery loads
    document.addEventListener('DOMContentLoaded', function() {
      if (typeof $ !== 'undefined') {
        initCopyDelegation();
        initSearchTracking();
      }
    });
  }

  // ─── Copy-icon tooltips ────────────────────────────────────────────────────
  // The copy icons used to carry a native title="Copy". They now get a
  // Bootstrap tooltip instead. The text comes from data-tip when present
  // ("Copy URL", "Copy example (url)"), else "Copy"; aria-label stays on the
  // element for screen readers. Safe to call again with a container after
  // inserting rows (search tables): already-initialised icons are skipped, and
  // it does nothing when jQuery or the Bootstrap tooltip plugin is missing.
  // Touch screens get no tooltip at all. A tap fires the emulated hover/focus
  // first, the tooltip opens over the icon and the click lands on
  // .tooltip-inner instead of the icon, so the copy never happened (measured
  // 14-12 on the corner icons of .code-block, Chrome and WebKit as iPhone 14).
  // iOS also drops the click when a hover handler changes the page. A touch
  // screen has no hover to explain the icon to anyway: aria-label stays.
  function canHover() {
    try { return !window.matchMedia || window.matchMedia('(hover: hover)').matches; } catch (e) { return true; }
  }
  function initCopyTooltips(root) {
    if (!canHover()) return;
    if (typeof $ === 'undefined' || !$.fn || typeof $.fn.tooltip !== 'function') return;
    try {
      var $els = root ? $(root).find('.tf-copy').addBack('.tf-copy') : $('.tf-copy');
      $els.each(function() {
        var $el = $(this);
        if ($el.data('tfCopyTip')) return;
        $el.data('tfCopyTip', true);
        $el.tooltip({
          title: function() { return this.getAttribute('data-tip') || 'Copy'; },
          placement: 'top',
          container: 'body',   // icons sit inside <pre> blocks that clip overflow
          // Bootstrap's default boundary is the scroll parent: for an icon in a
          // <pre> with overflow-x:auto that is the ~45px tall box itself, so
          // Popper squeezed the tooltip on top of the icon and the click hit
          // .tooltip-inner (4 of 4 /api/ icons, mouse, 14-12). The viewport is.
          boundary: 'window',
          trigger: 'hover focus'
        });
      });
    } catch (e) { /* a tooltip failure must never break copying */ }
  }
  if (typeof $ !== 'undefined') {
    $(function() { initCopyTooltips(); });
    // Safety net for icons inserted after DOM ready: first hover/focus
    // initialises the tooltip and shows it right away.
    $(document).off('mouseenter.tfcopytip focusin.tfcopytip').on('mouseenter.tfcopytip focusin.tfcopytip', '.tf-copy', function() {
      if ($(this).data('tfCopyTip') || !canHover()) return;
      initCopyTooltips(this);
      if ($.fn.tooltip) { try { $(this).tooltip('show'); } catch (e) {} }
    });
  } else {
    document.addEventListener('DOMContentLoaded', function() { initCopyTooltips(); });
  }

  // ─── Phone filter placeholder ──────────────────────────────────────────────
  // On phones the live IOC tables hide the "Search:" label text (table.css,
  // 14-12) and keep one full-width filter box; the placeholder says what it
  // does. Desktop keeps its label and gets no placeholder.
  if (typeof $ !== 'undefined') {
    $(document).on('init.dt', function(e, settings) {
      try {
        if (!window.matchMedia || !window.matchMedia('(max-width: 575.98px)').matches) return;
        if (!$(settings.nTable).hasClass('tf-live-table')) return;
        // DataTables writes placeholder="" itself, so test the value, not the attribute.
        $(settings.nTableWrapper).find('.dataTables_filter input').filter(function() { return !this.placeholder; }).attr('placeholder', 'Filter these IOCs');
      } catch (err) { /* cosmetic only */ }
    });
  }

  // ─── Search tracking ───────────────────────────────────────────────────────
  // Delegated so it never competes with the page's own submit handler: this
  // listener only records, it never preventDefaults or stops propagation.
  function initSearchTracking() {
    if (typeof $ === 'undefined') return;
    $(document).off('submit.tftrack').on('submit.tftrack', '#iocLookupForm, #feedExplorerForm', function() {
      track('search', { form: this.id === 'feedExplorerForm' ? 'feed-explorer' : 'ioc-lookup' });
    });
  }

  // ─── Lazy initialization on viewport intersection ──────────────────────────
  // Mirrors the lazyChart() pattern in graphs.html for any expensive init
  // (DataTables on search/researchers, etc.). Runs callback once when target
  // enters the viewport with a rootMargin preload buffer. Falls back to
  // immediate execution when IntersectionObserver isn't available.
  // Returns the IntersectionObserver instance (so a caller that tears down a
  // batch of these early, e.g. a grid rebuild, can call .disconnect() on the
  // ones that never fired) or null when the callback already ran synchronously
  // (no element, or no IntersectionObserver support). Existing callers that
  // ignore the return value are unaffected.
  function lazyInViewport(elementOrId, callback, rootMargin) {
    var el = typeof elementOrId === 'string'
      ? document.getElementById(elementOrId) : elementOrId;
    if (!el || !('IntersectionObserver' in window)) { callback(); return null; }
    var done = false;
    var obs = new IntersectionObserver(function(entries) {
      if (done) return;
      for (var i = 0; i < entries.length; i++) {
        if (entries[i].isIntersecting) {
          done = true;
          obs.disconnect();
          callback();
          return;
        }
      }
    }, { rootMargin: rootMargin || '300px' });
    obs.observe(el);
    return obs;
  }

  // ─── Umami custom events ───────────────────────────────────────────────────
  // The tracker loads async on every page; if it has not landed yet (or an
  // ad-blocker dropped it) this is a no-op, never an exception inside a user
  // action handler.
  function track(name, data) {
    try {
      if (window.umami && typeof window.umami.track === 'function') {
        window.umami.track(name, data);
      }
      // Own counter: only the name of the action, never `data`.
      if (typeof window.__mvEvent === 'function') window.__mvEvent(name);
    } catch (e) { /* analytics must never break a click handler */ }
  }

  // ─── Site theme (light/dark) ───────────────────────────────────────────────
  // Contract shared with the inline init snippet (scripts/templates/_theme_init.html.j2):
  // <html data-site-theme="light|dark"> is the RESOLVED theme, localStorage
  // 'site-theme' = 'light'|'dark' is the explicit choice (absent = follow the
  // system). The init snippet sets the attribute before first paint; this
  // handler owns the toggle button, the live system-follow, cross-tab sync and
  // the `site-themechange` event (charts listen to it). Embedded tweets
  // (widgets.js) read the twitter:widgets:theme meta only when they render, so
  // a toggle does not repaint tweets already on the page: they follow on the
  // next load (re-rendering them is neither cheap nor safe).
  (function initSiteTheme() {
    var doc, root, mq;
    try { doc = document; root = doc.documentElement; mq = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)'); } catch (e) { return; }
    if (!root || !root.setAttribute || !doc.querySelectorAll) return;

    function stored() {
      try {
        var v = window.localStorage.getItem('site-theme');
        return (v === 'light' || v === 'dark') ? v : null;
      } catch (e) { return null; }
    }
    function systemTheme() { return mq && mq.matches ? 'dark' : 'light'; }
    function resolved() { return stored() || systemTheme(); }

    function paint(theme) {
      var changed = root.getAttribute('data-site-theme') !== theme;
      root.setAttribute('data-site-theme', theme);
      root.style.colorScheme = theme;
      // Tweet embeds: keep the widgets meta in step for tweets rendered later.
      var meta = doc.querySelector('meta[name="twitter:widgets:theme"]');
      if (theme === 'dark' && !meta && doc.head) {
        meta = doc.createElement('meta');
        meta.name = 'twitter:widgets:theme';
        meta.content = 'dark';
        doc.head.appendChild(meta);
      } else if (theme === 'light' && meta && meta.parentNode) {
        meta.parentNode.removeChild(meta);
      }
      var tc = doc.querySelector('meta[name="theme-color"]');
      if (tc) {
        if (!tc.hasAttribute('data-light')) tc.setAttribute('data-light', tc.getAttribute('content') || '');
        tc.setAttribute('content', theme === 'dark' ? '#192734' : tc.getAttribute('data-light'));
      }
      var btns = doc.querySelectorAll('[data-theme-toggle]');
      for (var i = 0; i < btns.length; i++) {
        var b = btns[i];
        var label = theme === 'dark'
          ? (b.getAttribute('data-label-to-light') || 'Switch to light theme')
          : (b.getAttribute('data-label-to-dark') || 'Switch to dark theme');
        b.setAttribute('aria-label', label);
        b.removeAttribute('title');
      }
      return changed;
    }
    function announce(theme) {
      try { doc.dispatchEvent(new CustomEvent('site-themechange', { detail: { theme: theme } })); } catch (e) {}
    }
    function apply(theme) { if (paint(theme)) announce(theme); }

    // Labels must reflect the theme the init snippet already set.
    function syncLabels() { paint(root.getAttribute('data-site-theme') === 'dark' ? 'dark' : (root.getAttribute('data-site-theme') === 'light' ? 'light' : resolved())); }
    if (doc.readyState === 'loading') doc.addEventListener('DOMContentLoaded', syncLabels); else syncLabels();

    doc.addEventListener('click', function (ev) {
      var t = ev.target;
      var btn = t && t.closest ? t.closest('[data-theme-toggle]') : null;
      if (!btn) return;
      ev.preventDefault();
      var next = root.getAttribute('data-site-theme') === 'dark' ? 'light' : 'dark';
      try { window.localStorage.setItem('site-theme', next); } catch (e) { /* blocked storage: works for this page view only */ }
      apply(next);
    });

    // Follow the system live, but only while the visitor has made no choice.
    if (mq) {
      var onSys = function () { if (!stored()) apply(systemTheme()); };
      if (mq.addEventListener) mq.addEventListener('change', onSys);
      else if (mq.addListener) mq.addListener(onSys);
    }
    // Another tab changed the choice (or cleared it).
    window.addEventListener('storage', function (ev) {
      if (ev.key === 'site-theme' || ev.key === null) apply(resolved());
    });
  })();



  // ─── Chart theme helpers (Chart.js pages: trends, graphs) ──────────────────
  // Colours come from the --tf-chart-* / --tf-ioc-* tokens of css/tweetfeed.css:
  // the light value of each token is the literal the pages used to hard-code, so
  // light charts are unchanged. Charts read them when they are CREATED and again
  // on `site-themechange` (mutate options + chart.update(), never a reload).
  var CHART_TOKENS = {
    text:        ['--tf-chart-text', '#858796'],
    title:       ['--tf-chart-title', '#6e707e'],
    grid:        ['--tf-chart-grid', 'rgb(234, 236, 244)'],
    tipBg:       ['--tf-chart-tip-bg', 'rgb(255,255,255)'],
    tipBorder:   ['--tf-chart-tip-border', '#dddfeb'],
    hoverBorder: ['--tf-chart-hover-border', 'rgba(234, 236, 244, 1)'],
    arcBorder:   ['--tf-chart-arc-border', '#fff'],
    lineRgb:     ['--tf-chart-line-rgb', '78, 115, 223'],
    url:         ['--tf-ioc-url', '#0026E6'],
    domain:      ['--tf-ioc-domain', '#3399FF'],
    ip:          ['--tf-ioc-ip', '#02bf0f'],
    sha256:      ['--tf-ioc-sha256', '#FFC34D'],
    md5:         ['--tf-ioc-md5', '#ffc591']
  };
  function isDark() {
    try { return document.documentElement.getAttribute('data-site-theme') === 'dark'; } catch (e) { return false; }
  }
  function chartTheme() {
    var out = { dark: isDark() }, cs = null;
    try { cs = window.getComputedStyle(document.documentElement); } catch (e) {}
    Object.keys(CHART_TOKENS).forEach(function (k) {
      var v = cs ? String(cs.getPropertyValue(CHART_TOKENS[k][0]) || '').trim() : '';
      out[k] = v || CHART_TOKENS[k][1];
    });
    out.line = 'rgba(' + out.lineRgb + ', 1)';
    out.lineFill = function (a) { return 'rgba(' + out.lineRgb + ', ' + a + ')'; };
    return out;
  }
  // Data colours that are too dark to read on the dark card (#7315BF, #082A33 ...)
  // are lifted toward white until they reach a relative luminance of ~0.2; light
  // theme returns the colour untouched. Accepts #rgb / #rrggbb, anything else passes through.
  function chartInk(color) {
    if (!isDark() || typeof color !== 'string') return color;
    var m = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(color.trim());
    if (!m) return color;
    var h = m[1].length === 3 ? m[1].replace(/./g, '$&$&') : m[1];
    var c = [0, 2, 4].map(function (i) { return parseInt(h.substr(i, 2), 16); });
    function lin(x) { x /= 255; return x <= 0.03928 ? x / 12.92 : Math.pow((x + 0.055) / 1.055, 2.4); }
    function lum(v) { return 0.2126 * lin(v[0]) + 0.7152 * lin(v[1]) + 0.0722 * lin(v[2]); }
    var t = 0, v = c;
    while (lum(v) < 0.2 && t < 1) {
      t += 0.05;
      v = c.map(function (x) { return Math.round(x + (255 - x) * t); });
    }
    return '#' + v.map(function (x) { return ('0' + x.toString(16)).slice(-2); }).join('');
  }
  function onThemeChange(fn) {
    try { document.addEventListener('site-themechange', function () { try { fn(chartTheme()); } catch (e) {} }); } catch (e) {}
  }

  // ─── Expose public API ─────────────────────────────────────────────────────
  var api = {
    escapeHtml: escapeHtml,
    parseCSV: parseCSV,
    csvJSON: parseCSV,            // legacy alias (drop-in replacement)
    copyToClipboard: copyToClipboard,
    initCopyTooltips: initCopyTooltips,
    downloadCSV: downloadCSV,
    exportTableToCSV: exportTableToCSV,
    addZero: addZero,
    numberFormat: numberFormat,
    number_format: numberFormat,  // legacy alias (snake_case)
    formatDateLong: formatDateLong,
    safeGet: safeGet,
    showLoadError: showLoadError,
    destroyDataTableIfExists: destroyDataTableIfExists,
    trackInterval: trackInterval,
    clearTrackedIntervals: clearTrackedIntervals,
    lazyInViewport: lazyInViewport,
    track: track,
    chartTheme: chartTheme,
    chartInk: chartInk,
    onThemeChange: onThemeChange,
  };

  window.TweetFeed = window.TweetFeed || {};
  Object.assign(window.TweetFeed, api);

  // Legacy globals (for gradual migration from inline scripts)
  window.csvJSON = parseCSV;
  window.escapeHtml = escapeHtml;

  // Break opportunities for long IOC values (14-12): a <wbr> after . / - ? = _ :
  // so a phone wraps "events.teams.|microsoft.com" at the dot instead of
  // mid-word. Takes text that is ALREADY escaped; none of those characters
  // occurs inside an entity (&amp; &#39; ...), and <wbr> adds no text, so
  // copy, filter and CSV export read exactly the same value as before.
  // Wrapped in span.tf-v: the phone row lays the cell out as a flex box, where
  // every <wbr> would otherwise split the text into separate flex items.
  function wbrIoc(escaped) { return '<span class="tf-v">' + String(escaped).replace(/([.\/\-?=_:])/g, '$1<wbr>') + '</span>'; }
  window.wbrIoc = wbrIoc;
  window.copyClipboard = function(text) { copyToClipboard(text, null); };
  window.addZero = addZero;
  window.number_format = numberFormat;
  window.formatDateLong = formatDateLong;

  // Legacy downloadCSV(csvString, filename) - matches the inline signature
  // used by 9 pages before dedupe. Writes a pre-joined CSV string as a Blob.
  window.downloadCSV = function(csv, filename) {
    var blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
    var url = URL.createObjectURL(blob);
    var a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.style.display = 'none';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
    track('export-csv', { file: filename });
  };

  // Legacy exportTableToCSV(filename) - scrapes the first <table> on the
  // page starting at row index 2 (skipping header + DataTables filter row)
  // and downloads it. Used by 9 generic pages; index.html keeps its own
  // custom variant that does column skipping + URL extraction.
  if (!window.exportTableToCSV) {
    window.exportTableToCSV = function(filename) {
      var csv = [];
      var rows = document.querySelectorAll('table tr');
      for (var i = 2; i < rows.length; i++) {
        var row = [];
        var cols = rows[i].querySelectorAll('td, th');
        for (var j = 0; j < cols.length; j++) row.push(cols[j].innerText);
        csv.push(row.join(','));
      }
      window.downloadCSV(csv.join('\n'), filename);
    };
  }
})(window);

// Escape closes the phone menu and gives the focus back to its button.
document.addEventListener('keydown', function (e) {
  if (e.key !== 'Escape') return;
  var panel = document.getElementById('tf-mpanel');
  if (!panel || !panel.classList.contains('show')) return;
  var burger = document.querySelector('.tf-nav-burger[data-target="#tf-mpanel"]');
  if (window.jQuery && window.jQuery.fn.collapse) window.jQuery(panel).collapse('hide');
  else { panel.classList.remove('show'); if (burger) burger.setAttribute('aria-expanded', 'false'); }
  if (burger) burger.focus();
});

// Reduced motion: jQuery fades and slides (card and new-row animations) jump to their end state.
if (window.jQuery && window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
  window.jQuery.fx.off = true;
}
