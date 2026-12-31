// Blender Hub.app: the window of the Blender Hub app on a Mac. Built on this machine by install.py with osacompile, which
// comes with macOS, so the repository carries no binary. It asks app/server.py for the address of the page (which starts
// the server when there is none) with the Python chosen by the installer (Resources/launcher.json) and shows it.
// macOS keeps it to one window: opened again, that one comes to the front. It never activates itself: when an agent starts
// it ("open -g") the keyboard stays where it is.
ObjC.import('Cocoa'); ObjC.import('WebKit');
const G = {}, me = Application.currentApplication(); me.includeStandardAdditions = true;
const quote = s => "'" + String(s).replace(/'/g, "'\\''") + "'";
const pt = () => /^pt/i.test(ObjC.unwrap($.NSLocale.preferredLanguages.objectAtIndex(0)));

function run() {
  try {
    const at = ObjC.unwrap($.NSBundle.mainBundle.resourcePath) + '/launcher.json';
    const cfg = JSON.parse(ObjC.unwrap($.NSString.stringWithContentsOfFileEncodingError(at, $.NSUTF8StringEncoding, null)));
    G.url = cfg.url || me.doShellScript(`${quote(cfg.python)} ${quote(cfg.server)} --address 2>&1`).trim().split(/[\r\n]+/).pop();
    if (!/^http:\/\/127\.0\.0\.1:\d+\//.test(G.url)) throw new Error(G.url);
    show();
  } catch (e) {
    me.displayDialog((pt() ? 'O Blender Hub não abriu.\n\n' : 'Blender Hub could not open.\n\n') + String(e.message || e).slice(-600), { buttons: ['OK'], defaultButton: 1 });
    $.NSApp.terminate(null);
  }
}

function show() {
  if (!$.HubWindow) ObjC.registerSubclass({ name: 'HubWindow', protocols: ['NSWindowDelegate'], methods: {
    'windowWillClose:': { types: ['void', ['id']], implementation: () => { bye(); $.NSApp.terminate(null); } } } });
  const box = $.NSMakeRect(0, 0, 1440, 900), w = $.NSWindow.alloc.initWithContentRectStyleMaskBackingDefer(box, 15, 2, false); // title, close, minimize, resize
  w.releasedWhenClosed = false; w.title = 'Blender Hub'; w.minSize = $.NSMakeSize(640, 420);
  w.backgroundColor = $.NSColor.colorWithSRGBRedGreenBlueAlpha(.07, .08, .09, 1);
  const web = $.WKWebView.alloc.initWithFrameConfiguration(box, $.WKWebViewConfiguration.alloc.init);
  w.contentView = web; w.center; w.setFrameAutosaveName('BlenderHub'); G.delegate = $.HubWindow.alloc.init; w.delegate = G.delegate;
  web.loadRequest($.NSURLRequest.requestWithURL($.NSURL.URLWithString(G.url)));
  G.win = w; G.web = web; w.makeKeyAndOrderFront(null); w.makeFirstResponder(web);
}

// the page cannot be trusted to say it when its window goes away
function bye() {
  const [base, key] = G.url.split('/#');
  try { me.doShellScript(`/usr/bin/curl -s -m 2 -X POST -H ${quote('Authorization: Bearer ' + key)} -H 'Content-Type: application/json' -d '{}' ${quote(base + '/api/bye')}`); } catch (e) { }
}

function reopen() { if (G.win) { if (G.win.isMiniaturized) G.win.deminiaturize(null); G.win.makeKeyAndOrderFront(null); } }
function idle() { return 3600; }
