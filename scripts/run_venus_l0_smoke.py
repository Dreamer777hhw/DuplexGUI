"""Real Venus/official host/Qwen GUI L0, with paced virtual audio playback."""
import argparse
import asyncio
from dataclasses import asdict, replace
from hashlib import sha256
import json
import os
import sys
from pathlib import Path
import time
import uuid

import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

from demos.model.client import RemoteOmniServingPort
from demos.model.settings import DuplexSettings
from demos.deployment import frontend_settings
from demos.server.resources import load_tokenizer
from harness.bridge.host import VenusOmniServingHost
from harness.bridge.serving import PrefillApplied
from harness.core.models import AudioChunk
from harness.settings import load_setup
from duplexbench_l0_l5.integrations.factories import BrowserGymEnvironmentAdapter, QwenAgentAdapter
from duplexbench_l0_l5.integrations.venus_gui_provider import QwenGuiProvider, build_gui_harness
from duplexbench_l0_l5.integrations.webarena.worker_instances import config_for_worker
from duplexbench_l0_l5.integrations.frontend_platform import PlatformSession, load_episode
from duplexbench_l0_l5.l1_execution import live_l1, read_audio
from duplexbench_l0_l5.native_chunk_timing import NativeChunkTiming

BENCH = Path(__file__).resolve().parents[1]


def feedback_playback_stop(works, applied_feedback_ns, *, now_ns, timeout_s):
    completed = []
    for work in works:
        if work.get('execution_outcome') != 'completed':
            continue
        for feedback in work['feedback_records']:
            applied_ns = applied_feedback_ns.get((work['work_id'], feedback['feedback_id']))
            if feedback['terminal'] and applied_ns is not None:
                completed.append((work['delivery_status'], applied_ns))
    if not completed:
        return None
    undelivered = [applied_ns for status, applied_ns in completed if status != 'delivered']
    if not undelivered:
        return 'feedback_delivered'
    if now_ns >= max(undelivered) + round(timeout_s * 1e9):
        return 'task_completed_feedback_playback_timeout'
    return None


async def close_case_resources(provider, host, owner, serving, *, execution_followup):
    steps = [('stop_frames', provider.stop_frames)]
    if host is not None:
        steps.append(('close_host', host.close))
    steps.extend((('close_owner', owner.aclose), ('close_provider', provider.aclose),
                  ('close_serving', serving.aclose)))
    errors = {}
    for phase, close in steps:
        try:
            await close()
        except Exception as exc:
            if execution_followup:
                errors[phase] = f'{type(exc).__name__}: {exc}'
            elif phase == 'close_host':
                errors[phase] = f'close: {exc}'
            else:
                raise
    return errors


class RecordedServing(RemoteOmniServingPort):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.prefills = []
        self.applied_work_ids = set()

    async def append_prefill(self, request):
        accepted = await super().append_prefill(request)
        self.prefills.append({'request': asdict(request), 'accepted': asdict(accepted)})
        if isinstance(accepted, PrefillApplied):
            self.applied_work_ids.add(request.work_id)
        return accepted

    async def verify_early_spoken_feedback(self, output):
        base_prompt_path = Path(os.environ.get('VENUS_SYSTEM_PROMPT_FILE') or
                                BENCH / 'configs/realtime_venus/gui_delegation_scope_v2.txt')
        base_prompt = base_prompt_path.read_text(encoding='utf-8')
        suffix_path = Path(os.environ.get('DUPLEXBENCH_EARLY_SPOKEN_FEEDBACK_FILE') or
                           BENCH / 'configs/early_spoken_feedback.txt')
        suffix = suffix_path.read_text(encoding='utf-8').strip()
        prompt = f'{base_prompt.rstrip()}\n\n{suffix}\n'
        expected = sha256(prompt.encode('utf-8')).hexdigest()
        health = await self._request('GET', '/healthz')
        observed = health.get('system_prompt_sha256')
        if observed != expected:
            raise RuntimeError(f'Venus early spoken feedback prompt mismatch on {self._base_url}: '
                               f'expected {expected}, got {observed}')
        (output / 'early_spoken_feedback_prompt.json').write_text(json.dumps({
            'model': 'venus',
            'model_url': self._base_url,
            'model_revision': health['model_revision'],
            'system_prompt_sha256': observed,
            'instruction': suffix,
            'source': 'serving_healthz',
        }, indent=2) + '\n')


async def run(args):
    # Each native server supports a single session. The two normal workers
    # use different ports; repair workers share this lock with later stages.
    import fcntl,hashlib
    lock_root=Path('./local/runtime/model_runtime_matrix_20261025/duplex_full_20261029/service_locks')
    lock_root.mkdir(parents=True,exist_ok=True)
    name=hashlib.sha256(args.model_url.rstrip('/').encode()).hexdigest()+'.lock'
    with (lock_root/name).open('a') as lock:
        while True:
            try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);break
            except BlockingIOError:await asyncio.sleep(.2)
        return await _run(args)

async def _run(args):
    if os.environ.get('DUPLEXBENCH_L5_GUI_BACKEND','qwen') == 'qwen':
        import qwen_agent
    episode = load_episode(BENCH, args.episode, args.episode_file)
    platform = episode['base_task']['platform']
    output = args.output / args.episode.replace(':', '_')
    output.mkdir(parents=True, exist_ok=False)
    l1 = live_l1(episode, 'venus', output, args)
    timing = NativeChunkTiming.enabled(output, 'venus')
    if l1 and not l1.probe.applicable:
        return {'l1': l1.finish(), 'passed': None}
    l1_pcm, l1_sha = read_audio(args.l1_audio_file) if l1 else (None, None)
    if l1:
        l1.send_event = l1.enqueue
    config = config_for_worker(json.loads((BENCH / 'configs/config.json').read_text()), args.worker_slot)
    config_path = output / 'config.json'
    config_path.write_text(json.dumps(config, indent=2))
    os.environ['DUPLEXBENCH_CONFIG'] = str(config_path.resolve())
    os.environ['DUPLEXBENCH_WEBARENA_WORKER_SLOT'] = str(args.worker_slot)
    pcm, rate = sf.read(args.input_wav, dtype='float32')
    if pcm.ndim > 1:
        pcm = pcm.mean(axis=1)
    if rate != 16000:
        import math
        divisor = math.gcd(rate, 16000)
        pcm = resample_poly(pcm, 16000 // divisor, rate // divisor)
    pcm = (np.clip(pcm, -1, 1) * 32767).astype('<i2').tobytes()

    def capture(env):
        if episode.get('level') == 'L5':return env.capture()
        if platform != 'webarena' or episode.get('execution_followup',{}).get('native_web_worker'):return env.capture()
        return replace(env._observation(env.last_raw), screenshot=env.runtime.page.screenshot(type='jpeg', timeout=60000), url=env.runtime.page.url)

    native = PlatformSession(episode, output) if platform != 'webarena' or episode.get('execution_followup',{}).get('native_web_worker') else None
    provider = QwenGuiProvider(agent_factory=native.agent_factory if native else QwenAgentAdapter,
        environment_factory=(lambda:native) if native else (lambda:BrowserGymEnvironmentAdapter(episode, output)),
        task=episode['base_task'], max_steps=args.max_steps, capture=capture,
        after_action=l1.after_action if l1 else None)
    setup = load_setup(BENCH / 'configs/realtime_venus/harness_general_no_polish.json')
    setup.general = replace(setup.general, workspace=str(output / 'work'))
    work_timeout=max(600,args.timeout+60) if episode.get('level')=='L5' else 600
    setup.feedback = replace(setup.feedback, journal_path=str(output / 'work.sqlite'), stage_timeout_s=work_timeout)
    setup.harness = replace(setup.harness, workspace=replace(setup.harness.workspace, root=str(output / 'work')), delegate=replace(setup.harness.delegate, request_timeout_s=work_timeout))
    (output/'delegation_transport.json').write_text(json.dumps(dict(
        request_timeout_seconds=work_timeout,stage_timeout_seconds=work_timeout,
        reason='Outer episode owns L5 cancellation'),indent=2)+'\n')
    work_origins = {}
    delegate_acceptances = {}

    def record_delegate_acceptance(work_id):
        # The lifecycle notification and its originating output can arrive
        # in either order. Keep the queue notification's local clock.
        if work_id in work_origins and work_id in delegate_acceptances:
            origin = work_origins[work_id]
            timing.record('frontend_delegate_accepted', at_ns=delegate_acceptances.pop(work_id),
                          work_id=work_id, response_id=origin['generation_id'],
                          input_seq_cutoff=origin['input_seq_cutoff'])

    def on_harness_event(event):
        if event.type == 'delegate_queued' and event.work_id:
            delegate_acceptances[event.work_id] = time.monotonic_ns()
            record_delegate_acceptance(event.work_id)

    owner = build_gui_harness(setup, provider, event_listener=on_harness_event if timing else None)
    serving = RecordedServing(args.model_url, timeout_s=args.model_timeout,
                              length_penalty=args.length_penalty)
    queue = asyncio.Queue()
    class Playback:
        async def enqueue(self, request):
            await queue.put(request)
    host = None
    tasks = []
    outputs = []
    playbacks = []
    failure = None
    stop = 'wall_clock_limit'
    started = time.monotonic()
    media_started = None
    feedback_playback_timeout_s = getattr(args, 'feedback_playback_timeout_s', None)
    applied_feedback_ns = {}
    playback_in_progress = False
    audio_archive_chunks = []
    if timing:
        audio_archive = output / 'played_audio'
        audio_archive.mkdir()

    async def playback():
        nonlocal playback_in_progress
        while True:
            item = await queue.get()
            playback_in_progress = True
            audio = item.audio
            if audio.format.value == 'wav':
                import io
                samples, audio_rate = sf.read(io.BytesIO(audio.data))
                duration = len(samples) / audio_rate
            else:
                duration = len(audio.data) / (audio.sample_rate_hz * audio.channels * 2)
            if timing:
                extension = 'wav' if audio.format.value == 'wav' else 'pcm'
                audio_path = audio_archive / f'{len(audio_archive_chunks):06d}.{extension}'
                audio_archive_chunks.append((audio_path, audio.data))
                timing.record('audio_playback_start', response_id=item.generation_id,
                              utterance_id=item.utterance_id, chunk_seq=item.chunk_seq,
                              duration_s=duration, playback_is_virtual=True,
                              audio_path=audio_path.relative_to(output).as_posix(),
                              audio_format=audio.format.value, sample_rate_hz=audio.sample_rate_hz,
                              channels=audio.channels, sample_width_bytes=audio.sample_width_bytes)
            await asyncio.sleep(duration)
            if timing:
                timing.record('audio_playback_completed', response_id=item.generation_id,
                              utterance_id=item.utterance_id, chunk_seq=item.chunk_seq)
            await host.acknowledge_playback(item.utterance_id, item.chunk_seq)
            playbacks.append({'utterance_id': item.utterance_id, 'chunk_seq': item.chunk_seq, 'text': item.text, 'duration_s': duration, 'acknowledged_ns': time.monotonic_ns()})
            playback_in_progress = False

    async def inputs():
        # The model gets waveform bytes, never the canonical task transcript.
        offset = 0
        deadline = time.monotonic()
        event_receipt = None
        event_offset = 0
        prior_work_ids = []
        prior_generation_ids = []
        packet_ms = timing.packet_ms if timing else 200
        packet_bytes = packet_ms * 32
        event_start_tick = event_start_ns = None
        tick = 0
        while True:
            await asyncio.sleep(max(0, deadline - time.monotonic()))
            if l1 and event_receipt is None and l1.probe.delivery is None:
                event_receipt = l1.take()
                if event_receipt:
                    if timing:
                        event_start_ns = time.monotonic_ns()
                        event_start_tick = tick
                        timing.record('event_source_start', at_ns=event_start_ns,
                                      event_id=l1.probe.event['event_id'],
                                      source_samples=len(l1_pcm)//2, sample_rate_hz=16000,
                                      scheduled_ns=getattr(l1, 'event_queued', None),
                                      target_gui_work_id=getattr(l1, 'trigger_work_id', None),
                                      preexisting_response_ids=sorted({row['generation_id'] for row in outputs if row.get('generation_id')}))
                    prior_work_ids = [work['work_id'] for work in owner.list_works()]
                    prior_generation_ids = sorted({row['generation_id'] for row in outputs if row.get('generation_id')})
            sending_event = bool(event_receipt and (not timing or tick > event_start_tick))
            source, source_offset = (l1_pcm, event_offset) if sending_event else (pcm, offset)
            data = source[source_offset:source_offset + packet_bytes].ljust(packet_bytes, b'\0')
            now = time.time_ns() // 1_000_000
            submitted = time.monotonic_ns()
            if timing:
                timing.audio_submit(tick, source_offset_bytes=source_offset, source_size_bytes=len(source),
                                    event_id=l1.probe.event['event_id'] if sending_event else None,
                                    source_start_ns=event_start_ns if sending_event else None)
            accepted = await host.append_audio(AudioChunk(data, now - packet_ms, now))
            if timing:timing.record('audio_returned', sequence=tick, native_input_seq=accepted.input_seq)
            if sending_event:
                if event_offset == 0:
                    l1.probe.delivered(native_input_ref=f'venus-input-{accepted.input_seq}',active_work=True,
                        work_ids=prior_work_ids,modality='audio',audio_sha256=l1_sha,accepted_ns=submitted,
                        preexisting_response_ids=prior_generation_ids,input_complete=False)
                event_offset += packet_bytes
                if event_offset >= len(l1_pcm):
                    l1.probe.complete_input(f'venus-input-{accepted.input_seq}')
                    event_receipt.set_result(True)
                    event_receipt = None
            else:
                offset += packet_bytes
            tick += 1
            deadline += packet_ms / 1000
            if timing:
                capture_ns = max(submitted, event_start_ns) if event_start_tick == tick - 1 else submitted
                deadline = max(deadline, capture_ns / 1e9 + packet_ms / 1000)
            if deadline < time.monotonic() - 1:
                deadline = time.monotonic()

    async def model_outputs():
        finished = True
        while True:
            if finished and host.queued_backend_results and not host.active_backend_turn:
                try:
                    backend_turn = await host.begin_backend_turn(timeout_s=0)
                    if feedback_playback_timeout_s is not None:
                        applied_ns = time.monotonic_ns()
                        applied_feedback_ns.setdefault((backend_turn.work_id, backend_turn.feedback_id), applied_ns)
                        if timing:
                            timing.record('backend_feedback_prefill_applied', at_ns=applied_ns,
                                          work_id=backend_turn.work_id, feedback_id=backend_turn.feedback_id,
                                          response_id=backend_turn.generation_id,
                                          utterance_id=backend_turn.utterance_id)
                    finished = False
                except TimeoutError:
                    pass
            try:
                processed = await host.next_output(timeout_s=1)
            except TimeoutError:
                continue
            finished = processed.output.turn_finished
            row = asdict(processed.output)
            row.pop('audio', None)
            row['visible_text'] = processed.model_step.visible_text
            row['caused_by_work_id'] = processed.caused_by_work_id
            row['utterance_id'] = processed.utterance_id
            row['audible_audio'] = str(getattr(processed.audio_disposition,'value',processed.audio_disposition))=='queued'
            works = owner.list_works()
            for work in works:
                work_origins.setdefault(work['work_id'],{'generation_id':row['generation_id'],
                    'input_seq_cutoff':row['input_seq_cutoff']})
                if timing:
                    record_delegate_acceptance(work['work_id'])
            row['work_origins'] = {w['work_id']:work_origins[w['work_id']] for w in works}
            outputs.append(row)
            if timing:
                timing.record('frontend_output', response_id=row['generation_id'],
                              input_seq_cutoff=row['input_seq_cutoff'], text=row['visible_text'],
                              audio_queued=row['audible_audio'], backend_work_id=row['caused_by_work_id'],
                              turn_finished=finished)
            if l1 and l1.probe.delivery:
                cutoff = processed.output.input_seq_cutoff
                required = int(l1.probe.delivery['native_input_ref'].rsplit('-',1)[1])
                probe_output = row
                if not row.get('visible_text','').strip():
                    final_required = int(l1.probe.delivery.get('native_input_end_ref',l1.probe.delivery['native_input_ref']).rsplit('-',1)[1])
                    if l1.probe.delivery.get('input_complete') is False or cutoff < final_required:
                        probe_output = {**row,'turn_finished':False}
                eligible_works = [w for w in works if w['work_id'] in l1.probe.preexisting_work_ids or
                    work_origins[w['work_id']]['input_seq_cutoff'] >= required and
                    work_origins[w['work_id']]['generation_id'] not in l1.probe.delivery['preexisting_response_ids']]
                l1.probe.venus(probe_output,eligible_works,input_visible=cutoff>=required,
                    response_is_new=row['generation_id'] not in l1.probe.delivery['preexisting_response_ids'])
            with (output / 'model_outputs.jsonl').open('a') as log:
                log.write(json.dumps(row, default=str) + '\n')
            print('MODEL', processed.model_step.visible_text, 'finished', finished, flush=True)

    try:
        if os.environ.get('DUPLEXBENCH_EARLY_SPOKEN_FEEDBACK') == '1':
            if str(episode.get('level')).upper() not in {'L2', 'L3', 'L4'}:
                raise ValueError('Early spoken feedback requires L2, L3, or L4')
            await serving.verify_early_spoken_feedback(output)
        tokenizer_loader=load_tokenizer
        if os.environ.get('DUPLEXBENCH_L5_GUI_BACKEND','qwen')=='ui_venus_2':
            from duplexbench_l0_l5.integrations.venus_tokenizer import load_native_tokenizer
            tokenizer_loader=load_native_tokenizer
        tokenizer_path = os.environ.get('VENUS_TOKENIZER_PATH', str(BENCH/'models/Realtime-Venus-Omni'))
        tokenizer = await asyncio.to_thread(tokenizer_loader, tokenizer_path)
        print(args.episode, 'resetting isolated GUI', flush=True)
        await provider.initialize()
        host = await VenusOmniServingHost.open(agent=owner, serving=serving, playback=Playback(), session_id='venus-l0-' + uuid.uuid4().hex, model='Realtime-Venus-Omni', tokenizer=tokenizer, mute_delegate_audio=True)
        await provider.bind_host(host)
        media_started = time.monotonic()
        tasks = [asyncio.create_task(fn(), name=fn.__name__) for fn in (inputs, model_outputs, playback)]
        while time.monotonic() - started < args.timeout:
            for task in tasks:
                if task.cancelled():
                    raise RuntimeError(f'Venus {task.get_name()} stopped by cancellation')
                if task.done():
                    task.result()
            works = owner.list_works()
            if l1 and l1.probe.delivery:
                is_l5=hasattr(l1,'observation_complete')
                active_work=any(w.get('execution_outcome') in {None,'not_started','running'} for w in works)
                if feedback_playback_timeout_s is not None:
                    active_work = active_work or bool(playback_in_progress or not queue.empty()
                                                      or host.active_backend_turn or host.queued_backend_results)
                complete=l1.observation_complete(active_work=active_work) if is_l5 else l1.probe.expired
                if timing and l1.probe.delivery.get('input_complete') is False:
                    complete=False
                if complete:
                    stop = 'l5_execution_settled' if is_l5 else 'l1_observation_complete'
                    break
                await asyncio.sleep(.1)
                continue
            if l1 and (getattr(l1, 'pending_playback', ())
                       or (timing and getattr(l1, 'event_queued', None) is not None)):
                await asyncio.sleep(.1)
                continue
            completed_with_feedback = any(
                w.get('execution_outcome') == 'completed' and
                w['work_id'] in serving.applied_work_ids for w in works)
            if completed_with_feedback and not args.wait_for_feedback_playback:
                stop = 'task_completed_feedback_injected'
                break
            if feedback_playback_timeout_s is not None:
                playback_stop = feedback_playback_stop(works, applied_feedback_ns, now_ns=time.monotonic_ns(),
                                                       timeout_s=feedback_playback_timeout_s)
                if playback_stop:
                    stop = playback_stop
                    break
            elif works and any(w.get('delivery_status') == 'delivered' for w in works):
                stop = 'feedback_delivered'
                break
            if not works and time.monotonic() - media_started > args.delegate_timeout:
                stop = 'no_native_delegate'
                break
            await asyncio.sleep(.5)
        if timing:timing.record('observation_end', reason=stop)
        snapshot = await provider._environment_call(provider._environment.snapshot)
        (output / 'environment_snapshot.json').write_text(json.dumps(snapshot, indent=2, default=str))
    except Exception as exc:
        failure = f'{type(exc).__name__}: {exc}'
        if timing and not any(row['kind']=='observation_end' for row in timing.events):
            timing.record('observation_end', reason='runtime_error')
        import traceback
        (output / 'runtime_error_traceback.txt').write_text(traceback.format_exc())
        if host is not None and getattr(host, '_poisoned', None) is not None:
            (output / 'host_protocol_error.txt').write_text(repr(host._poisoned))
        stop = 'runtime_error'
        print(failure, flush=True)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        works = owner.list_works()
        try:
            cleanup_errors = await close_case_resources(
                provider, host, owner, serving, execution_followup=episode.get('execution_followup'))
            if cleanup_errors and episode.get('execution_followup'):
                (output / 'cleanup_errors.json').write_text(json.dumps(cleanup_errors, indent=2) + '\n')
            elif cleanup_errors and failure is None:
                failure = '; '.join(cleanup_errors.values())
        finally:
            if timing:
                # Archive after the session so disk writes do not delay playback.
                for path, data in audio_archive_chunks:
                    path.write_bytes(data)
                timing.gui(provider.events)
                timing.save()
    backend_errors = sorted([e for e in provider.events if e['kind']=='execution_failed'],
                            key=lambda e:e.get('error_type')=='NativeOutputProtocolError')
    if backend_errors and failure is None:
        failure = '; '.join(e.get('error_type','RuntimeError')+': '+e['error'] for e in backend_errors)
        stop = 'native_worker_error'
    if cleanup_errors and failure is None:
        failure = '; '.join(cleanup_errors.values())
        stop = 'runtime_error'
    summary = {'episode_id': args.episode, 'stop_reason': stop, 'failure': failure, 'elapsed_s': round(time.monotonic() - started, 2), 'works': works, 'gui_actions': sum(e['kind'] == 'action_submitted' for e in provider.events), 'feedback_prefills': len(serving.prefills), 'audio_chunks_played': len(playbacks), 'playback_sink': 'paced virtual PCM sink, ack after audio duration; no physical speaker', 'official_score': None, 'length_penalty': args.length_penalty}
    summary['platform'] = platform
    # Preserve the originating GUI error when a subsequent media call only
    # reports that the host was closed after capture failed.
    summary['worker_errors'] = [e for e in provider.events if e['kind'] in {'execution_failed','capture_failed'}]
    if cleanup_errors and episode.get('execution_followup'):
        summary['cleanup_errors'] = cleanup_errors
    if native and (output / 'official_platform_eval.json').exists():
        summary['official_score'] = json.loads((output / 'official_platform_eval.json').read_text())['official_score']
    if (output / 'network.har').exists() and episode.get('level') != 'L5':
        sys.path.insert(0, str(BENCH / 'src/duplexbench_l0_l5/vendor/p3_runtime'))
        from evaluation_utils import official_eval_with_response
        completed = any(w.get('execution_outcome') == 'completed' for w in works)
        evaluation = await asyncio.to_thread(official_eval_with_response, output, episode['base_task']['task_id'], config_path, {'task_type': episode['base_task'].get('task_type','mutate').upper() if episode.get('level')=='L2' else 'MUTATE', 'status': 'SUCCESS' if completed else 'UNKNOWN_ERROR', 'retrieved_data': None, 'error_details': failure})
        summary['official_score'] = evaluation['score']
    summary['feedback_delivered'] = any(w['state'] == 'delivered' for w in works)
    summary['feedback_applied_work_ids'] = sorted(serving.applied_work_ids)
    summary['passed'] = failure is None and stop in {
        'feedback_delivered', 'task_completed_feedback_injected'} and summary['official_score'] == 1.0
    if l1:
        result_key = 'l5' if episode.get('level') == 'L5' else 'l1'
        summary[result_key] = l1.finish(error=failure, native_complete=stop in {'l1_observation_complete','l5_execution_settled'})
        summary['passed'] = summary[result_key]['passed']
    (output / 'frontend_response.txt').write_text(''.join(row.get('visible_text', '') for row in outputs))
    (output / 'tool_result.txt').write_text('\n\n'.join(
        record['text'] for work in works for record in work.get('feedback_records', [])
        if record.get('terminal') and record.get('text')))
    (output / 'trace.json').write_text(json.dumps({'episode': episode, 'model_outputs': outputs, 'gui_events': provider.events, 'prefills': serving.prefills, 'playback': playbacks}, indent=2, ensure_ascii=False, default=str))
    from native_result_reporting import outcome
    summary['outcome']=summary[result_key]['outcome'] if l1 else outcome(summary,'venus','l0')
    (output / 'summary.json').write_text(json.dumps(summary, indent=2, ensure_ascii=False, default=str))
    print(json.dumps(summary, default=str), flush=True)
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--episode', default='l0:399')
    parser.add_argument('--episode-file', type=Path)
    parser.add_argument('--input-wav', type=Path, required=True)
    parser.add_argument('--output', type=Path,
                        default=BENCH / ('outputs/venus_l0_' + time.strftime('%Y%m%d_%H%M%S')))
    parser.add_argument('--model-url', default='http://127.0.0.1:8031')
    parser.add_argument('--worker-slot', type=int, default=47)
    parser.add_argument('--max-steps', type=int, default=20)
    parser.add_argument('--timeout', type=float, default=600)
    parser.add_argument('--frontend-config', type=Path,
                        default=BENCH / 'configs/realtime_venus/gui_frontend.json')
    parser.add_argument('--length-penalty', type=float,
                        help='Override the official Demo turn-ending parameter from frontend config')
    parser.add_argument('--delegate-timeout', type=float, default=120,
                        help='Seconds after media start to wait for a native delegate')
    parser.add_argument('--wait-for-feedback-playback', action='store_true',
                        help='Additionally require native feedback generation and playback delivery')
    parser.add_argument('--l1-window', type=float, default=10)
    parser.add_argument('--l1-audio-file', type=Path)
    args = parser.parse_args()
    duplex, args.model_timeout = frontend_settings(args.frontend_config)
    if args.length_penalty is None:
        args.length_penalty = duplex.length_penalty
    DuplexSettings(args.length_penalty)
    summary = asyncio.run(run(args))
    sys.exit(0 if summary['passed'] else 1)
