// The tutorial: the app as a first opening sees it, told entirely in the chat. It starts from an
// empty chat and runs as a conversation built from what the chat already has: replies, the live
// copy of a control under a reply ([[show:id]]), and choice buttons ([[pick]]). Nothing outside
// the chat changes and there is no tour-only control. No model, no server. It starts by itself
// on a phone that has never run the app, and any time on "tutorial".
'use strict';

const TOUR = [
  'First, a brain. The lit chip is the one that answers you. No chip yet, or want another? Tap the empty socket and it shows what to paste on your computer.\n\n[[mod:brains]]',
  'This is konputer, a voice line into the projects on your computer. Run a Claude session from your phone. Notes, files and lookups are done on the machine itself, so Claude is kept for the thinking.',
  'Hold the talk button [[show:talk]] and speak. Or type, and attach files with the paperclip [[show:clip]].',
  'The project name [[show:projBtn]] picks the project, and the sliders by the gear [[show:projGear]] hold how it answers there. Hold a project in the list to change its brain or its color.',
  'Say "show commands" for what runs instantly. The power button [[show:wrapBtn]] saves and ends the session.'
];
let tourOn = false, tourAt = 0;

function tourSay(k) {
  tourAt = k;
  const last = k === TOUR.length - 1;
  const picks = last ? '- [[pick]] Finish' : '- [[pick]] Next\n- [[pick]] End tutorial';
  const el = bubble('comp tour', TOUR[k] + '\n\n' + picks);
  el.dataset.src = 'computer'; el.dataset.model = 'konputer'; modsRun(el, 0);
  // read aloud, each control lights as the voice names it; silent, they light one after another
  try {
    if (settings.speak) Reader.read(el, 0);
    else guideTo([...(el._guideIds || [])], true);
  } catch (e) {}
}
// a tapped choice in a tutorial reply stays on the phone (app.js pickChoose asks here first)
function tourPick(text) {
  const me = bubble('you tour', text); me.dataset.tour = '1';
  try { hush(); } catch (e) {}
  if (tourOn && text === 'Next') tourSay(tourAt + 1); else tourEnd();
}
function tourStart() {
  if (tourOn) return;
  tourOn = true;
  logEl.querySelectorAll('.tour').forEach(n => n.remove());
  document.body.classList.add('touring');
  tourSay(0);
}
function tourEnd() {
  tourOn = false;
  try { hush(); } catch (e) {}
  ++guideRun; guideHide(0);
  logEl.querySelectorAll('.tour').forEach(n => n.remove());
  document.body.classList.remove('touring');
  try { localStorage.removeItem('comms.tourDue'); } catch (e) {}
  histKey = ''; loadHistory(true, 80);
}
{
  let due = false;
  try {
    if (typeof FIRST_OPEN !== 'undefined' && FIRST_OPEN) localStorage.setItem('comms.tourDue', '1');
    due = localStorage.getItem('comms.tourDue') === '1';
  } catch (e) {}
  if (due && token && !/[?&]selftest=1/.test(location.search)) setTimeout(tourStart, 1500);
}
