"""Lehnt Cookie-Meldungen im Browser der Seitenleiste ab. SCRIPT läuft in jeder Seite und jedem Rahmen darin und klickt nur
auf „Ablehnen“, „Nur notwendige“ o. Ä., nie auf eine Zustimmung. Bietet eine Meldung das erst in ihren Einstellungen an,
geht es dorthin; einen Hinweis ohne Wahl blendet es aus. Verlangt eine Seite Zustimmung oder ein Abo, bleibt sie, wie sie
ist (wall). Sobald der Nutzer etwas anklickt, macht er selbst weiter. Seiten auf diesem PC bleiben, wie sie sind: Dort
probiert man vielleicht gerade seine eigene Meldung aus. STATE_JS → Stand der Seite."""

SCRIPT = r"""
(() => {
  if (window.__cookieNotice || /^(localhost|127\.0\.0\.1|\[::1\]|.*\.localhost)$/.test(location.hostname)) return;
  const inFrame = window !== window.top;
  const notice = {open: false, wall: false, clicks: [], used: false};  // used: hier wurde schon etwas bedient
  Object.defineProperty(window, '__cookieNotice', {value: notice});

  // Ablehnen-Knöpfe verbreiteter Cookie-Dienste
  const KNOWN = ['#onetrust-reject-all-handler', '.ot-pc-refuse-all-handler', '#CybotCookiebotDialogBodyButtonDecline',
    '#CybotCookiebotDialogBodyLevelButtonLevelOptinDeclineAll', '[data-testid="uc-deny-all-button"]',
    '#didomi-notice-disagree-button', '.didomi-continue-without-agreeing', '#truste-consent-required',
    'button.sp_choice_type_13', 'button.sp_choice_type_REJECT_ALL', '#W0wltc', '.klaro .cn-decline', '.cm-btn-decline',
    '.cmplz-deny', '.cky-btn-reject', '#cookie_action_close_header_reject', '.wt-cli-reject-btn', '.iubenda-cs-reject-btn',
    '.osano-cm-denyAll', '#tarteaucitronAllDenied2', '#cmpbntnotxt', '#cmpwelcomebtnno a',
    '[data-cookiefirst-action="reject"]', '#cookiescript_reject', '[data-tid="banner-decline"]', '#hs-eu-decline-button',
    '#shopify-pc__banner__btn-decline', '.ccm--decline-cookies', '#sp-cc-rejectall-link', '#gdpr-banner-decline',
    '.brlbs-btn-accept-only-essential', '[data-cookie-refuse]'].join(',');

  // Wo Meldungen stecken und woran man sie erkennt: am Namen des Kastens oder daran, dass er um Einwilligung bittet
  const NAMES = ['cookie', 'consent', 'gdpr', 'dsgvo', 'usercentrics'], NAMED = new RegExp(NAMES.join('|'), 'i');
  const DIALOG = '[role=dialog],[role=alertdialog],[aria-modal=true],dialog';
  const BOXES = DIALOG + ',#cmpbox,.ccm-root,' + [...NAMES, 'privacy', 'datenschutz'].map(n =>
    `[id*="${n}" i],[class*="${n}" i],[aria-label*="${n}" i]`).join(',');
  const ABOUT = /cookie|consent|gdpr|dsgvo|tracking|privatsph|privacy|datenschutz|einwillig/i;
  const ASKS = new RegExp('(verwend|nutz|setze|einsatz|speicher|\\buse[sd]?\\b|\\busing\\b|\\bstore|utilis|utiliz|usamos|usiamo|' +
    'gebruik|använd|anvend|bruker)[^\\n]{0,90}cookie|cookies?[^\\n]{0,90}(verwend|nutzung|genutzt|gesetzt|gespeichert|' +
    'zustimm|einwillig|akzept|accept|erlaub|allow|technolog|\\bused?\\b|consent|partner|datenschutz|privacy|utilis)|' +
    'cookie[- ]?(einstellung|hinweis|präferenz|auswahl|setting|preference|consent|notice)|gdpr|dsgvo|' +
    'personalisierte (werbung|anzeigen|inhalte)|personali[sz]ed (ads|advertising|content)|' +
    '(einwilligung|zustimmung|consent)[^]{0,300}(partner|dienst|vendor|technolog|verarbeit|process)|' +
    '(ihre|deine|your) (privatsphäre|privacy)|vie privée|tracking[^]{0,200}(werbung|zustimm|einwillig|consent|advertis)', 'i');
  const FRAME = /consent|cookie|gdpr|dsgvo|privacy|usercentrics|\bcmp\b|message_id=/i;   // Adressen von Rahmen dafür
  const OWN_PAGE = /^(consent|guce|cookies?|(my)?privacy)\./.test(location.hostname);  // die ganze Seite fragt danach

  const word = s => new RegExp('(^|[^\\p{L}])(' + s + ')($|[^\\p{L}])', 'u');
  const NEEDED = 'notwendig\\p{L}*|erforderlich\\p{L}*|essen[zt]iell\\p{L}*|technisch\\p{L}*|necessar\\p{L}*|essential|required|' +
    'nécessaires|necesari\\p{L}*|noodzakelijk\\p{L}*|nødvendig\\p{L}*|nödvändig\\p{L}*|niezbędn\\p{L}*|necessári\\p{L}*';
  const DENY = 'ablehnen|verweigern|verbieten|reject|decline|deny|refuse|disagree|opt out|refuser|rechazar|denegar|' +
    'rifiut\\p{L}*|weigeren|afwijzen|afvis|avvisa|neka|avvis|odrzu\\p{L}*|rejeitar|recusar';
  const ALL = 'alle[sn]?|all|tout|tous|todo|todas|tutti|tutto|wszystk\\p{L}*';
  const NO = [  // der Reihe nach: je weiter vorn, desto besser
    word('(' + ALL + ')[^]*[^\\p{L}](' + DENY + ')|(' + DENY + ')[^]*[^\\p{L}](' + ALL + ')'), word(DENY),
    new RegExp('(ohne|without|sans|sin|senza|zonder|sem|utan|uden) .*(zustimm|einwillig|akzeptier|annehm|annahme|accept|' +
      'agree|consent|aceptar|aceitar)'),
    word('(nur|ausschließlich|lediglich|only|solo|sólo|alleen|kun|endast|bare|tylko|apenas|uniquement)[^]*[^\\p{L}](' +
      NEEDED + ')'),
    word('(' + NEEDED + ')[^]*[^\\p{L}](only|nur)'),
    new RegExp('^(' + NEEDED + ')( notwendige)?( cookies)? (akzeptieren|erlauben|zulassen|verwenden|übernehmen|annehmen)$|' +
      '^(accept|allow|use) (the )?(strictly )?(necessary|essential|required)( cookies)?$', 'u'),
    /(nicht|not|don.?t|niet) (zu|zustimm|akzeptier|einverstanden|annehm|erlaub|accept|agree|consent|allow)/,
    /^(nein|no|non|nee|nej)([ ,]+(danke|thanks|thank you|merci|gracias|grazie))?$/];
  const YES = new RegExp('(' + ALL + ') .*(akzeptier|zulassen|erlauben|annehm|zustimm|bestätig|aktivier|auswähl|accept|' +
    'allow|agree|enable|select|aceptar|accetta)|^(akzeptier|zustimm|einverstanden|annehm|ich stimme (?!nicht)|accept|' +
    'agree|allow|i agree|ok$|okay$|verstanden|got it|alles klar)', 'u');
  const DONE = new RegExp('akzeptier|accept|agree|zustimm|einverstanden|akkoord|aceptar|acepto|accett|zgadzam|aceit|' +
    'godkänn|tillad|godta|^(ja|yes|ok|okay|weiter|continue|verstanden|got it)( |,|$)|^(×|✕|x|schließen|close|dismiss)$');
  const MORE = new RegExp('einstellung|optionen|anpassen|verwalten|auswahl|individuell|zwecke|präferenz|konfigur|settings|' +
    'options|preferences|manage|custom|choices|configur|paramétr|instell|beheer|gestisci|opciones|gestionar');
  const SAVE = new RegExp('speicher|sichern|bestätig|übernehm|anwenden|(auswahl|ausgewählte[mn]?) (erlauben|akzeptieren|' +
    'zustimmen)|save|confirm|submit|apply|enregistrer|guardar|salva|opslaan|bevestig');
  const PAID = 'abo|abos|abonn\\p{L}*|abbon\\p{L}*|pur|contentpass|werbefrei\\p{L}*|subscri\\p{L}*|suscri\\p{L}*|kaufen|' +
    'bezahl\\p{L}*|pay', PRICE = /€|£|\$/;
  const paid = t => word(PAID).test(t) || PRICE.test(t);
  const COSTS = word(PAID + '|login|log in|einloggen|anmelden|sign in'), costs = t => COSTS.test(t) || PRICE.test(t);
  const PAY = new RegExp('(^|[^\\p{L}])pur([^\\p{L}]|$)|contentpass|werbefrei|ad-free|' +
    '(abo|subscri)[^]{0,120}(€|euro|£|\\$|monat|month)|(€|£|\\$)[^]{0,40}(monat|month)', 'iu');
  const BUTTON = 'button,[role=button],input[type=button],input[type=submit],a';
  const SWITCH = 'input[type=checkbox],[role=switch]';
  const FIELD = ['checkbox', 'radio', 'button', 'submit', 'hidden'].reduce((s, t) => s + `:not([type=${t}])`, 'input') +
    ',textarea';

  const style = el => getComputedStyle(el);
  const visible = el => { const r = el.getBoundingClientRect(), s = style(el);
    return r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.display !== 'none' && s.opacity !== '0'; };
  const rendered = el => style(el).display === 'contents' ? [...el.children].some(rendered) : el.checkVisibility ?
    el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true}) : el.getClientRects().length > 0;
  const text = el => (el.innerText || el.value || el.getAttribute('aria-label') || el.title || el.textContent || '')
    .replace(/\s+/g, ' ').trim().toLowerCase();
  const size = el => (el.innerText || '').length;
  const name = el => el.id + ' ' + el.getAttribute('class') + ' ' + el.getAttribute('aria-label');
  const parent = el => el.parentElement || el.getRootNode().host || null;
  const isBox = el => /fixed|sticky/.test(style(el).position) || el.matches(DIALOG);
  const floats = el => { for (let e = el; e && e !== document.body; e = parent(e)) if (isBox(e)) return true; return false; };
  const isPage = el => el === document.body || el === document.documentElement ||
    !!el.querySelector('main,article,[role=main]');
  const leads = el => el.tagName === 'A' && /^(https?:)?\/\/|^\/|^[\w-]+\.\w/.test(el.getAttribute('href') || '');
  const yes = t => YES.test(t) && !word(NEEDED).test(t);
  const rank = t => t && t.length < 90 && !costs(t) && !yes(t) ? NO.findIndex(r => r.test(t)) : -1;

  // [Element, Text, führt weg], auch in verschachtelten Bausteinen (Shadow DOM); steht der Text außen, zählt der Baustein
  const buttons = box => { const out = [];
    const search = root => { for (const el of root.querySelectorAll('*')) {
      if (el.matches(BUTTON)) { if (!el.disabled && visible(el)) out.push([el, text(el), leads(el)]); }
      else if (el.shadowRoot) { const b = el.shadowRoot.querySelector('button,[role=button]');
        if (b && !text(b) && text(el)) { if (visible(b)) out.push([b, text(el)]); } else search(el.shadowRoot); } } };
    if (box.shadowRoot) search(box.shadowRoot);
    search(box); return out; };

  let shadows = [], round = 0;
  const roots = () => {
    if (round++ % 4 === 0) { shadows = [];
      const search = root => { for (const el of root.querySelectorAll('*'))
        if (el.shadowRoot) { shadows.push(el.shadowRoot); search(el.shadowRoot); } };
      search(document); }
    return [document, ...shadows]; };

  const hasFields = el => [...el.querySelectorAll(FIELD)].some(visible);  // ein Formular ist keine Cookie-Meldung
  const wording = el => el !== document.body ? el.innerText || '' :
    [el, ...shadows.flatMap(root => [...root.children])].map(e => e.innerText || '').join('\n');
  const asks = el => { const t = wording(el);
    return t.length > 20 && t.length < 300000 && ABOUT.test(t) && ASKS.test(t) && !hasFields(el); };
  // Oft trägt nur ein Teil der Meldung einen passenden Namen: bis zum schwebenden Kasten darum herum gehen
  const whole = el => { let box = el;
    for (let e = el; e && !isPage(e); e = parent(e)) if (isBox(e)) box = e;
    return box; };
  // Kästen ohne Namen: was an den üblichen Stellen über der Seite schwebt
  const floating = () => [[.5, .5], [.5, .97], [.5, .03], [.08, .93], [.92, .93]].map(([x, y]) =>
    document.elementFromPoint(innerWidth * x, innerHeight * y)).filter(el => el && floats(el)).map(whole);
  const notices = () => { const out = [];
    const boxes = roots().flatMap(root => [...root.querySelectorAll(BOXES)].slice(0, 150));
    for (const el of new Set([...boxes, ...floating()])) {
      if (isPage(el) || !rendered(el)) continue;
      const named = NAMED.test(name(el)) && ABOUT.test(el.innerText || '') && !hasFields(el), box = whole(el);
      if (!out.includes(box) && (named && (size(el) < 3000 || floats(el)) || floats(el) && asks(el))) out.push(box); }
    if (!out.length && (OWN_PAGE || inFrame && FRAME.test(location.href)) && asks(document.body))
      out.push(document.body);
    return out.map(box => [box, buttons(box)]).filter(([, all]) => all.some(([, t]) => DONE.test(t) || rank(t) >= 0))
      .map(([box, all]) => [box, all.filter(([, , away]) => !away).map(([b, t]) => [b, t]),
                            PAY.test(wording(box)) || all.some(([, t]) => paid(t))]); };

  let off = false, last = null, lastTime = 0, times = 0, seen = 0, settings = 0, handled = false;
  const mayClick = () => {  // lädt sich eine Seite nach dem Ablehnen immer wieder neu, irgendwann aufhören
    try { const [n, since, page] = JSON.parse(sessionStorage.__cookieNotice || '[0,0,""]');
      const fresh = Date.now() - since > 60000 || page !== location.pathname;
      sessionStorage.__cookieNotice = JSON.stringify(fresh ? [1, Date.now(), location.pathname] : [n + 1, since, page]);
      return fresh || n < 8; } catch (e) { return notice.clicks.length < 8; } };
  const click = (el, t, what) => {
    if (el === last && Date.now() - lastTime < 2500) return;  // die Meldung verschwindet gerade
    times = el === last ? times + 1 : 1;
    if (times > 3 || !mayClick()) { off = true; notice.open = false; return; }
    last = el; lastTime = Date.now(); notice.clicks.push(what + ': ' + t.slice(0, 60));
    if (what !== 'settings') handled = true;
    el.click(); };

  const hide = box => {
    let whole = box;
    for (let e = box; e && !isPage(e); e = parent(e)) if (isBox(e) && size(e) < size(box) * 1.5 + 50) whole = e;
    if (whole.close) whole.close();
    whole.style.setProperty('display', 'none', 'important');
    for (const e of document.body.querySelectorAll('div')) {  // der abgedunkelte Hintergrund
      const r = e.getBoundingClientRect();
      if (r.width >= innerWidth * .95 && r.height >= innerHeight * .95 && style(e).position === 'fixed' &&
          !e.innerText.trim() && !e.querySelector('img,video,canvas,iframe'))
        e.style.setProperty('display', 'none', 'important'); }
    for (const e of [document.documentElement, document.body])
      if (style(e).overflowY === 'hidden') e.style.setProperty('overflow-y', 'auto', 'important');
    handled = true; notice.clicks.push('hidden'); };

  const step = () => {
    if (off || !document.body || Date.now() - lastTime < 700) return;
    notice.open = notice.wall = false;
    if (inFrame && (innerWidth < 250 || innerHeight < 80)) return;
    for (const root of roots()) for (const el of root.querySelectorAll(KNOWN))
      if (visible(el) && !costs(text(el))) { notice.open = true; return click(el, text(el), 'known'); }
    if (notice.used) return;
    const found = notices();
    if (!found.length) { seen = 0;
      if (size(document.body) < 4000 && asks(document.body) && PAY.test(document.body.innerText)) notice.wall = true;
      return; }
    seen = seen || Date.now();
    const usable = (box, b) => box === document.body || floats(b) || NAMED.test(name(box));
    let best = null, place = NO.length;
    for (const [box, all] of found) for (const [b, t] of all) {  // mehrere gleiche: je Zweck einer, siehe unten
      const r = rank(t), single = r === 0 || all.filter(([, other]) => other === t).length === 1;
      if (r >= 0 && r < place && single && usable(box, b)) { best = [b, t]; place = r; } }
    notice.open = true;
    if (best) return click(...best, 'declined');
    if (handled) { notice.open = false; return; }  // schon abgelehnt; übrig ist höchstens der Knopf für die Einstellungen
    if (Date.now() - seen < 900) return;  // manche bauen ihre Knöpfe erst nach und nach auf
    if (found.some(([, , paid]) => paid)) { notice.wall = true; notice.open = false; return; }
    for (const [box, all] of found) {  // in den Einstellungen: alles aus, speichern
      const switches = [...box.querySelectorAll(SWITCH)], refuse = all.filter(([b, t]) => rank(t) === 1 && usable(box, b));
      const save = all.find(([b, t]) => SAVE.test(t) && !yes(t) && !costs(t) && usable(box, b));
      if (save && (switches.length || refuse.length)) {
        const on = s => (s.checked || s.getAttribute('aria-checked') === 'true') && !s.disabled &&
          s.getAttribute('aria-disabled') !== 'true';
        refuse.forEach(([b]) => b.click());
        switches.filter(on).forEach(s => s.click());
        return click(...save, 'saved'); } }
    if (settings < 2 && (!settings || Date.now() - lastTime > 2500)) for (const [box, all] of found) {
      const more = all.find(([b, t]) => t.length < 60 && MORE.test(t) && !SAVE.test(t) && !costs(t) && !yes(t) &&
        usable(box, b));
      if (more) { settings++; seen = 0; return click(...more, 'settings'); } }
    if (Date.now() - seen < 2500) return;
    if (OWN_PAGE) { notice.wall = true; notice.open = false; return; }
    const box = found.map(([b]) => b).filter(b => b !== document.body && floats(b) && size(b) < 5000).pop();
    if (box) hide(box); else { notice.open = false; off = true; } };

  const begin = Date.now();
  let timer = 0, until = begin + 20000, told = 'falsefalse';
  const run = () => {
    const start = performance.now();
    try { step(); } catch (e) { notice.error = String(e); }
    const {open, wall} = notice, now = `${open}${wall}`;
    if (inFrame && now !== told) {  // steckt die Meldung in einem Rahmen, erfährt es die Seite
      told = now; window.top.postMessage({cookieNotice: {open, wall}}, '*'); }
    const pause = Math.max(Date.now() - begin < 6000 ? 250 : 600, 20 * (performance.now() - start));
    timer = Date.now() < until ? setTimeout(run, pause) : 0; };
  const inner = new Map();
  notice.state = () => {
    clearTimeout(timer); run();
    const all = [notice, ...[...inner].filter(([w]) => !w.closed).map(([, s]) => s)];
    return {open: all.some(s => s.open), wall: all.some(s => s.wall), clicks: notice.clicks.length}; };
  if (!inFrame) addEventListener('message', e => {
    if (e.source && e.data && e.data.cookieNotice) inner.set(e.source, e.data.cookieNotice); });
  addEventListener('DOMContentLoaded', () => new MutationObserver(() => {  // spätere Meldungen hängen sich unten an die Seite
    until = Math.max(until, Date.now() + 4000); if (!timer) run(); }).observe(document.body, {childList: true}));
  addEventListener('click', e => {
    if (e.isTrusted && e.composedPath().some(el => el.matches && el.matches(BUTTON + ',input,label')))
      off = !(notice.open = false); }, true);
  run();
})();
"""

STATE_JS = "JSON.stringify(window.__cookieNotice ? window.__cookieNotice.state() : null)"
