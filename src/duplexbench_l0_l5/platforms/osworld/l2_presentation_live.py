"""Save-As checks using the original native Impress model and readonly imports."""
import json
from .l2_desktop_settings import guest_json
from .l2_live_document import GUEST_CODE


class PresentationReader:
    def __init__(self, env, source, revised, original_output):
        self.env, self.source, self.revised = env, source, revised
        self.paths = sorted({source, revised, original_output})
        self.uid = None

    def native(self, path, readonly=False):
        args = [path, None if readonly else self.uid, 'saved_presentation_path', readonly]
        code = ('import subprocess,json\n'
                'r=subprocess.run(["/usr/bin/python3","-c",' + repr(GUEST_CODE) + ',' + repr(json.dumps(args)) + '],capture_output=True,text=True,timeout=90)\n'
                'if r.returncode:raise ValueError(r.stderr[-2000:])\nprint(r.stdout)')
        return guest_json(self.env, code)

    def read(self):
        from urllib.parse import unquote, urlsplit
        before = self.native(self.source)
        if self.uid is None:
            if not before['open'] or not before.get('uid'):
                raise ValueError('original native Impress document not bound')
            self.uid = before['uid']
        files = {}
        for path in self.paths:
            item = self.native(path, readonly=True)
            files[path] = item.get('live_values') if item['open'] else None
        after = self.native(self.source)
        if before != after:
            raise ValueError('readonly file import changed original native model')
        return {'presentation_location': unquote(urlsplit(before['url']).path) if before['open'] else None,
                'live_presentation': before.get('live_values'), 'presentation_files': files}

    def evaluate(self, baseline, final):
        expected = baseline['live_presentation']
        checks = {'original_presentation_remains_open': final['live_presentation'] is not None,
                  'revised_save_as_location': final['presentation_location'] == self.revised,
                  'live_slides_notes_media_and_links_preserved': final['live_presentation'] == expected,
                  'revised_file_contains_original_presentation': final['presentation_files'][self.revised] == expected,
                  'original_input_preserved': final['presentation_files'][self.source] == baseline['presentation_files'][self.source]}
        return {'assessed': True, 'passed': all(checks.values()), 'checks': checks}
