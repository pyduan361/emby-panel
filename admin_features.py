"""Administrative templates, reviewed batches and bounded audit history."""
import hashlib
import json
import secrets
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor


class AdminFeatures:
    def feature_error(self, status, message):
        # Supplied by PanelHandler to keep its ApiError identity under test imports.
        raise NotImplementedError

    def api_templates_list(self):
        return self.send_json({'items': self.server.panel.state.setdefault('policy_templates', [])})

    def api_template_create(self, body):
        panel = self.server.panel
        name = str(body.get('name') or '').strip()[:80]
        uid = str(body.get('source_user_id') or '')
        if not name or not uid:
            self.feature_error(400, '请输入模板名称并选择来源用户')
        user = panel.emby().call('GET', '/Users/' + urllib.parse.quote(uid, safe=''), timeout=8)
        policy = user.get('Policy') or {}
        allowed = ['EnableRemoteAccess', 'EnableContentDownloading', 'EnableLiveTvAccess',
                   'EnableMediaPlayback', 'EnableVideoPlaybackTranscoding', 'EnableAudioPlaybackTranscoding',
                   'EnablePlaybackRemuxing', 'EnableSyncTranscoding', 'EnableAllFolders', 'EnabledFolders',
                   'EnableAllDevices', 'EnabledDevices', 'EnableSubtitleDownloading', 'EnableSubtitleManagement']
        item = {'id': secrets.token_hex(12), 'name': name, 'source_user_id': uid,
                'source_username': user.get('Name', ''), 'created_at': int(time.time()),
                'policy': {k: policy[k] for k in allowed if k in policy}}
        with panel.state_store.lock:
            panel.state.setdefault('policy_templates', []).append(item)
            panel.save_state()
        panel.audit('template_create', [uid], detail=name)
        return self.send_json({'ok': True, 'item': item})

    def api_template_delete(self, tid):
        panel = self.server.panel
        with panel.state_store.lock:
            panel.state['policy_templates'] = [t for t in panel.state.setdefault('policy_templates', []) if t['id'] != tid]
            panel.save_state()
        panel.audit('template_delete')
        return self.send_json({'ok': True})

    def _policy_digest(self, policy):
        return hashlib.sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()

    def api_batch_preview(self, body):
        panel = self.server.panel
        ids = body.get('user_ids')
        if not isinstance(ids, list) or not 1 <= len(ids) <= 50:
            self.feature_error(400, '每次请选择 1–50 个用户')
        ids = list(dict.fromkeys(str(x) for x in ids))
        action = body.get('action')
        if action not in ('template', 'enable', 'disable'):
            self.feature_error(400, '不支持的批量操作')
        template = None
        if action == 'template':
            template = next((t for t in panel.state.setdefault('policy_templates', []) if t['id'] == body.get('template_id')), None)
            if not template:
                self.feature_error(404, '权限模板不存在')
        def preview_one(uid):
            row = {'id': uid, 'name': uid, 'allowed': False}
            try:
                user = panel.emby().call('GET', '/Users/' + urllib.parse.quote(uid, safe=''), timeout=8)
                policy = user.get('Policy') or {}
                row['name'] = user.get('Name') or uid
                if action == 'disable' and policy.get('IsAdministrator'):
                    raise ValueError('管理员不能批量禁用')
                updates = dict(template['policy']) if template else {'IsDisabled': action == 'disable'}
                row.update(allowed=True, changes={k: {'before': policy.get(k), 'after': v} for k, v in updates.items() if policy.get(k) != v},
                           updates=updates, digest=self._policy_digest(policy))
            except Exception as exc:
                row['error'] = str(getattr(exc, 'message', '无法读取用户或操作不允许'))[:160]
            return row
        with ThreadPoolExecutor(max_workers=min(8, len(ids)), thread_name_prefix='batch-preview') as pool:
            rows = list(pool.map(preview_one, ids))
        token = secrets.token_urlsafe(24)
        now = int(time.time())
        with panel.state_store.lock:
            panel.batch_previews = {k: v for k, v in panel.batch_previews.items() if v['expires'] > now}
            panel.batch_previews[token] = {'owner': self.cookie_token(), 'expires': now + 300, 'action': action, 'rows': rows}
        return self.send_json({'token': token, 'items': [{k: v for k, v in row.items() if k not in ('updates', 'digest')} for row in rows]})

    def api_batch_apply(self, body):
        panel = self.server.panel
        token = str(body.get('token') or '')
        with panel.state_store.lock:
            rec = panel.batch_previews.get(token)
            if not rec or rec['owner'] != self.cookie_token() or rec['expires'] <= int(time.time()):
                self.feature_error(409, '预览已失效，请重新预览')
            panel.batch_previews.pop(token, None)
        def apply_one(row):
            uid = row['id']
            result = {'id': uid, 'name': row['name'], 'ok': False}
            try:
                if not row['allowed']:
                    raise ValueError(row.get('error', '该用户不能执行'))
                with panel.user_lock(uid):
                    user = panel.emby().call('GET', '/Users/' + urllib.parse.quote(uid, safe=''), timeout=8)
                    policy = user.get('Policy') or {}
                    if self._policy_digest(policy) != row['digest']:
                        raise ValueError('用户权限已改变，请重新预览')
                    policy.update(row['updates'])
                    panel.emby().call('POST', '/Users/' + urllib.parse.quote(uid, safe='') + '/Policy', policy, timeout=8)
                    if 'IsDisabled' in row['updates']:
                        with panel.state_store.lock:
                            panel.state['users_meta'].setdefault(uid, {}).pop('disabled_by_expiry', None)
                result.update(ok=True, message='已完成')
            except ValueError as exc:
                result['error'] = str(exc)
            except Exception:
                result['error'] = 'Emby 操作失败，请检查连接和权限'
            panel.audit('batch_' + rec['action'], [uid], result='ok' if result['ok'] else 'failed', changed_fields=list(row.get('updates', {})))
            return result
        with ThreadPoolExecutor(max_workers=min(8, len(rec['rows'])), thread_name_prefix='batch-apply') as pool:
            results = list(pool.map(apply_one, rec['rows']))
        panel.save_state()
        succeeded = sum(1 for r in results if r['ok'])
        return self.send_json({'results': results, 'succeeded': succeeded, 'failed': len(results) - succeeded})

    def api_audit_list(self, query):
        return self.send_json({'items': list(reversed(self.server.panel.state.setdefault('audit_log', [])))[0:100]})
