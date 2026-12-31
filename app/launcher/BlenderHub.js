// Blender Hub.app: the window of the Blender Hub app on a Mac. Built on this machine by install.py with osacompile, which
// comes with macOS, so the repository carries no binary. It asks app/server.py for the address of the page (which starts
// the server when there is none) with the Python chosen by the installer (app/launcher.json, in the folder of the hub that
// Resources/launcher.json names) and shows it.
// macOS keeps it to one window: opened again, that one comes to the front. It never activates itself: when an agent starts
// it ("open -g") the keyboard stays where it is.
ObjC.import('Cocoa'); ObjC.import('WebKit');
const G = {}, me = Application.currentApplication(); me.includeStandardAdditions = true;
const quote = s => "'" + String(s).replace(/'/g, "'\\''") + "'";
const pt = () => /^pt/i.test(ObjC.unwrap($.NSLocale.preferredLanguages.objectAtIndex(0)));

const read = at => { const s = ObjC.unwrap($.NSString.stringWithContentsOfFileEncodingError(at, $.NSUTF8StringEncoding, null)); if (!s) throw new Error('File not found: ' + at); return JSON.parse(s); };

function server(what) {
  const home = read(ObjC.unwrap($.NSBundle.mainBundle.resourcePath) + '/launcher.json').home, cfg = read(home + '/app/launcher.json');
  return me.doShellScript(`${quote(cfg.python)} ${quote(home + '/app/server.py')} ${what} 2>&1`).trim();
}

function address() {
  const url = server('--address').split(/[\r\n]+/).pop();
  if (!/^http:\/\/127\.0\.0\.1:\d+\/#./.test(url)) throw new Error(url);
  return url;
}

function run() {
  try { G.url = address(); show(); } catch (e) {
    const how = '\n\nbash install.sh --app';
    me.displayDialog((pt() ? 'O Blender Hub não abriu.\n\n' : 'Blender Hub could not open.\n\n') + String(e.message || e).slice(-600)
      + (pt() ? '\n\nPara consertar, rode isto na pasta do Blender Hub:' : '\n\nTo repair it, run this in the Blender Hub folder:') + how, { buttons: ['OK'], defaultButton: 1 });
    $.NSApp.terminate(null);
  }
}

function show() {
  if (!$.HubWindow) ObjC.registerSubclass({ name: 'HubWindow', protocols: ['NSWindowDelegate'], methods: {
    'windowWillClose:': { types: ['void', ['id']], implementation: () => $.NSApp.terminate(null) },
    'appWillEnd:': { types: ['void', ['id']], implementation: bye } } });  // the window, Cmd+Q, the menu and the Dock all end here
  const box = $.NSMakeRect(0, 0, 1440, 900), w = $.NSWindow.alloc.initWithContentRectStyleMaskBackingDefer(box, 15, 2, false); // title, close, minimize, resize
  w.releasedWhenClosed = false; w.title = 'Blender Hub'; w.minSize = $.NSMakeSize(640, 420);
  w.backgroundColor = $.NSColor.colorWithSRGBRedGreenBlueAlpha(.07, .08, .09, 1);
  const web = $.WKWebView.alloc.initWithFrameConfiguration(box, $.WKWebViewConfiguration.alloc.init);
  w.contentView = web; w.center; w.setFrameAutosaveName('BlenderHub'); G.delegate = $.HubWindow.alloc.init; w.delegate = G.delegate;
  $.NSNotificationCenter.defaultCenter.addObserverSelectorNameObject(G.delegate, 'appWillEnd:', 'NSApplicationWillTerminateNotification', $());
  G.win = w; G.web = web; load(); w.makeKeyAndOrderFront(null); w.makeFirstResponder(web);
}

// the page cannot be trusted to say it when its window goes away
function bye() { if (!G.gone) { G.gone = true; try { server('--bye'); } catch (e) { } } }

function load() { G.web.loadRequest($.NSURLRequest.requestWithURL($.NSURL.URLWithString(G.url))); }

function reopen() {
  if (!G.win) return;
  if (G.win.isMiniaturized) G.win.deminiaturize(null);
  G.win.makeKeyAndOrderFront(null);
  try { const url = address(); if (url !== G.url) { G.url = url; load(); } } catch (e) { }  // the server had ended and has another address now
}
function idle() { return 3600; }
