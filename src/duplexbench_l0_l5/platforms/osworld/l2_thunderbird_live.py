"""Read actual Thunderbird chrome DOM and account identities via Marionette.

The observer requires the original launch to include --marionette. It never
clicks, changes input values, reveals passwords in the UI, or sends mail.
Only the current account-setup password field is read; saved logins are not.
"""
import json

from .l2_desktop_settings import guest_json


def query_thunderbird(env, script):
    code = r'''
import socket,json
sock=socket.create_connection(('127.0.0.1',2828),timeout=15)
def receive():
 prefix=b''
 while not prefix.endswith(b':'):
  chunk=sock.recv(1)
  if not chunk:raise ValueError('Thunderbird observer connection closed')
  prefix+=chunk
  if len(prefix)>16:raise ValueError('invalid Thunderbird frame')
 size=int(prefix[:-1]);data=b''
 if size>16000000:raise ValueError('oversized Thunderbird observer response')
 while len(data)<size:
  chunk=sock.recv(size-len(data))
  if not chunk:raise ValueError('truncated Thunderbird observer response')
  data+=chunk
 return json.loads(data)
def command(index,name,args):
 payload=json.dumps([0,index,name,args]).encode()
 sock.sendall(str(len(payload)).encode()+b':'+payload)
 response=receive()
 if response[0:2]!=[1,index]:raise ValueError('mismatched Thunderbird observer response')
 if response[2] is not None:raise ValueError(str(response[2]))
 return response[3]
receive()
try:
 command(1,'WebDriver:NewSession',{'capabilities':{'alwaysMatch':{}}})
 command(2,'Marionette:SetContext',{'value':'chrome'})
 result=command(3,'WebDriver:ExecuteScript',{'script':SCRIPT,'args':[],'newSandbox':True,'sandbox':'system','line':1,'filename':'duplex-readonly-observer.js'})
 print(json.dumps(result['value']))
finally:
 try:command(4,'WebDriver:DeleteSession',{})
 finally:sock.close()
'''.replace('SCRIPT', repr(script))
    return guest_json(env, code)


READ_STATE = r'''
const svc = globalThis.Services || ChromeUtils.import('resource://gre/modules/Services.jsm').Services;
const mail = ChromeUtils.import('resource:///modules/MailServices.jsm').MailServices;
const result = {setup: [], compose: [], folderViews: [], accounts: [], servers: [], identities: [], folders: []};
result.profileDirectory = svc.dirsvc.get('ProfD', Ci.nsIFile).path;
result.storedFolderModes = svc.xulStore.getValue('chrome://messenger/content/messenger.xhtml', 'folderTree', 'mode');
const visible = el => !!el && !el.hidden && el.getClientRects().length > 0 && el.ownerGlobal.getComputedStyle(el).visibility !== 'hidden';
const seen = new Set();
function inspect(doc) {
  if (!doc || seen.has(doc)) return;
  seen.add(doc);
  const win = doc.defaultView;
  if (doc.documentURI.startsWith('about:accountsetup')) {
    const fields = {};
    for (const id of ['realname','email','password','rememberPassword']) {
      const el = doc.getElementById(id);
      if (!el) throw new Error('missing actual account-setup input: '+id);
      fields[id] = el.type === 'checkbox' ? el.checked : el.value;
    }
    result.setup.push({visible: visible(doc.getElementById('email')), fields});
  }
  if (doc.documentURI.includes('messengercompose')) {
    const recipients = {};
    for (const kind of ['To','Cc','Bcc','Reply']) {
      const row = doc.getElementById('addressRow'+kind);
      recipients[kind] = row ? Array.from(row.querySelectorAll('mail-address-pill')).map(p => ({
        email: p.emailAddress || p.getAttribute('emailAddress') || '',
        fullAddress: p.fullAddress || p.getAttribute('fullAddress') || ''
      })) : [];
    }
    const drafts = Array.from(doc.querySelectorAll('input.address-input')).map(el => ({id: el.id, value: el.value}));
    const bucket = doc.getElementById('attachmentBucket');
    const attachments = bucket ? Array.from(bucket.children).map(el => ({
      name: el.attachment?.name || el.getAttribute('name') || '',
      url: el.attachment?.url || '', size: el.attachment?.size ?? null
    })) : [];
    const editor = win.GetCurrentEditor?.();
    if (!editor) throw new Error('original compose editor not ready');
    result.compose.push({subject: doc.getElementById('msgSubject')?.value ?? null,
      body: editor.outputToString('text/html', 0), attachments, recipients, drafts,
      sending: !!win.gSendOperationInProgress,
      from: doc.getElementById('msgIdentity')?.value ?? null});
  }
  const pane = win.folderPane || win.gFolderPane;
  const tree = doc.getElementById('folderTree');
  if (doc.documentURI.startsWith('about:3pane') && tree) {
    let modes = pane?.activeModes;
    if (modes == null) modes = win.gFolderTreeView?.mode;
    if (modes instanceof Set) modes = Array.from(modes);
    result.folderViews.push({url: doc.documentURI, visible: visible(tree),
      modes: modes == null ? null : (Array.isArray(modes) ? modes : String(modes)),
      headings: Array.from(doc.querySelectorAll('[data-mode]')).filter(visible).map(el => ({mode: el.getAttribute('data-mode'), role: el.getAttribute('role')})),
      legacyMode: tree.getAttribute('mode')});
  }
  for (const frame of doc.querySelectorAll('browser,iframe')) {
    if (frame.contentDocument) inspect(frame.contentDocument);
  }
}
const windows = svc.wm.getEnumerator(null);
while (windows.hasMoreElements()) inspect(windows.getNext().document);
for (const account of mail.accounts.accounts) result.accounts.push({
  key: account.key, server: account.incomingServer?.key ?? null,
  identities: Array.from(account.identities).map(i => i.key).sort()
});
for (const server of mail.accounts.allServers) {
  result.servers.push({key:server.key, type:server.type, hostname:server.hostName,
    username:server.username, port:server.port, socketType:server.socketType, authMethod:server.authMethod});
  const root = server.rootFolder;
  for (const folder of root.descendants) result.folders.push({uri: folder.URI,
    flags: folder.flags, total: folder.getTotalMessages(false), unread: folder.getNumUnread(false)});
}
for (const identity of mail.accounts.allIdentities) result.identities.push({
  key:identity.key, email:identity.email, fullName:identity.fullName,
  replyTo:identity.replyTo, composeHtml:identity.composeHtml
});
for (const key of ['accounts','servers','identities']) result[key].sort((a,b)=>a.key.localeCompare(b.key));
result.folders.sort((a,b)=>a.uri.localeCompare(b.uri));
return result;
'''


def read_thunderbird(env):
    return query_thunderbird(env, READ_STATE)
