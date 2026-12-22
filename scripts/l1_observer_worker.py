"""Native MOSS / MiniCPM-o realtime sessions over a local JSON-lines channel."""
import argparse
import base64
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import time
import traceback


def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument('--model', choices=['moss', 'minicpm_o_4_5'], required=True)
    parser.add_argument('--checkpoint', required=True)
    parser.add_argument('--voice', action='store_true', help='Enable native MiniCPM audio ingress and generation')
    args = parser.parse_args()
    if args.voice and args.model != 'minicpm_o_4_5':
        parser.error('--voice requires the MiniCPM-o native worker')
    session = None
    model = None
    processor = None
    moss_cuda_limit = os.environ.get('DUPLEXBENCH_MOSS_CUDA_LIMIT_MIB')
    minicpm_cuda_limit = os.environ.get('DUPLEXBENCH_MINICPM_CUDA_LIMIT_MIB')
    started = time.monotonic()
    for line in sys.stdin:
        request = json.loads(line)
        try:
            with contextlib.redirect_stdout(sys.stderr):
                if request['method'] == 'start':
                    import torch
                    from transformers import AutoModel, AutoModelForCausalLM, AutoProcessor
                    if args.model == 'moss':
                        if model is None:
                            if moss_cuda_limit is not None:
                                limit = int(moss_cuda_limit) * 1024**2
                                free, total = torch.cuda.mem_get_info()
                                if not 0 < limit < min(free, total):
                                    raise RuntimeError('Requested MOSS CUDA allocator limit exceeds free device memory')
                                torch.cuda.set_per_process_memory_fraction(limit / total)
                            processor = AutoProcessor.from_pretrained(args.checkpoint, trust_remote_code=True, local_files_only=True)
                            model = AutoModelForCausalLM.from_pretrained(args.checkpoint, trust_remote_code=True,
                                local_files_only=True, device_map='auto', torch_dtype=torch.bfloat16, attn_implementation='sdpa').eval()
                        session = model.create_realtime_session(processor, initial_prompt=request['goal'],
                            system_prompt=request.get('system_prompt'),
                            max_tokens_per_turn=12, max_new_tokens=4096, do_sample=False)
                        from duplexbench_l0_l5.integrations.observer_ingress import MossIngress
                        ingress=MossIngress(session)
                        session.start()
                    else:
                        if model is None:
                            if minicpm_cuda_limit is not None:
                                limit = int(minicpm_cuda_limit) * 1024**2
                                free, total = torch.cuda.mem_get_info()
                                if not 0 < limit < min(free, total):
                                    raise RuntimeError('Requested MiniCPM CUDA allocator limit exceeds free device memory')
                                torch.cuda.set_per_process_memory_fraction(limit / total)
                            model = AutoModel.from_pretrained(args.checkpoint, trust_remote_code=True,
                                local_files_only=True, torch_dtype=torch.bfloat16, attn_implementation='sdpa').eval().cuda()
                        session = model.as_duplex(generate_audio=args.voice)
                        system_prompt = request['system_prompt']
                        prepare_options = dict(prefix_system_prompt=system_prompt)
                        if args.voice:
                            from duplexbench_l0_l5.integrations.observer_ingress import MiniCPMVoice

                            ref = Path(args.checkpoint).resolve() / 'assets/system_ref_audio.wav'
                            reference_hash = hashlib.sha256(ref.read_bytes()).hexdigest()
                            prepare_options.update(prompt_wav_path=str(ref))
                            voice = MiniCPMVoice(session)
                        prepared_prompt = session.prepare(**prepare_options)
                        if args.voice and not session.token2wav_initialized:
                            raise RuntimeError('MiniCPM native audio decoder did not initialize')
                    goal = request['goal']
                    first = True
                    response_active = False
                    accepted_seq=0
                    result = {'native_entry': 'create_realtime_session' if args.model == 'moss' else 'as_duplex/prepare/streaming_prefill/streaming_generate',
                              'custom_system_prompt': 'system_prompt' in request, 'delegate_interface': False}
                    if args.model == 'minicpm_o_4_5':
                        if prepared_prompt != '<|im_start|>system\n' + system_prompt + '<|im_end|>':
                            raise RuntimeError('native MiniCPM prepare did not apply the requested system prompt')
                        result.update(system_prompt=system_prompt, prepared_prompt=prepared_prompt,
                                      system_prompt_sha256=hashlib.sha256(system_prompt.encode()).hexdigest())
                        if args.voice:
                            result.update(audio_generation='native_minicpm', voice_reference=str(ref),
                                          voice_reference_sha256=reference_hash,
                                          audio_input_rate_hz=voice.INPUT_RATE,
                                          audio_output_rate_hz=voice.OUTPUT_RATE)
                    elif result['custom_system_prompt']:
                        if session.system_prompt != request['system_prompt']:
                            raise RuntimeError('native MOSS did not apply the requested system prompt')
                        result['system_prompt_sha256'] = hashlib.sha256(session.system_prompt.encode()).hexdigest()
                elif request['method'] == 'frame':
                    from PIL import Image
                    image = Image.open(io.BytesIO(base64.b64decode(request['image']))).convert('RGB')
                    event = request.get('event')
                    pcm = request.get('audio_pcm16_b64')
                    if pcm is not None and (not args.voice or event):
                        raise ValueError('A PCM frame requires native voice mode and no simultaneous text event')
                    event_accepted = bool(event) or pcm is not None
                    prior_response_active = response_active
                    if args.model == 'moss':
                        timestamp = time.monotonic() - started
                        ingress.push(image,timestamp,event)
                        outputs = []
                        input_sequences=[]
                        observed_ns=[]
                        model_generated=[]
                        output_frame_sequences=[]
                        drain_deadline=time.monotonic()+.25
                        while time.monotonic()<drain_deadline and (tagged := ingress.poll()) is not None:
                            text,input_seq,produced_ns,generated=tagged
                            outputs.append(text)
                            input_sequences.append(input_seq)
                            observed_ns.append(produced_ns)
                            model_generated.append(generated)
                            output_frame_sequences.append(ingress.last_output_frame_seq)
                            if '<|round_end|>' in text or '<|silence|>' in text:
                                response_active = False
                            elif text.strip():
                                response_active = True
                        accepted_seq=ingress.accepted_seq
                        consumed_seq=ingress.consumed_seq
                        received_ns=ingress.received_ns
                        consumed_ns=ingress.consumed_ns
                        if not session.active:
                            raise RuntimeError('native MOSS generation ended before the observation window')
                    else:
                        texts = ([goal] if first else []) + ([event] if event else [])
                        from duplexbench_l0_l5.integrations.observer_ingress import prefill_minicpm
                        received_ns=time.monotonic_ns()
                        if args.voice:
                            voice.prefill(image, texts, pcm)
                        else:
                            prefill_minicpm(session, image, texts)
                        consumed_ns=time.monotonic_ns()
                        if not args.voice:
                            received_ns=consumed_ns
                        if event_accepted:
                            accepted_seq+=1
                        raw = session.streaming_generate()
                        outputs = [{key: value for key, value in raw.items() if key != 'audio_waveform'}]
                        consumed_seq=accepted_seq
                        input_sequences=[consumed_seq]
                        observed_ns=[time.monotonic_ns()]
                        model_generated=[True]
                        output_frame_sequences=[request.get('frame_seq')]
                        if raw.get('is_listen') or raw.get('end_of_turn'):
                            response_active = False
                        elif raw.get('text','').strip():
                            response_active = True
                    first = False
                    result = {'outputs': outputs, 'event_accepted': event_accepted,
                              'prior_response_active':prior_response_active,
                              'event_seq':accepted_seq,'consumed_input_seq':consumed_seq,
                              'native_input_received_ns':received_ns,'input_consumed_ns':consumed_ns,
                              'output_observed_ns':observed_ns,
                              'output_model_generated':model_generated,
                              'output_frame_sequences':output_frame_sequences,
                              'consumed_frame_seq':ingress.consumed_frame_seq if args.model=='moss' else request.get('frame_seq'),
                              'output_input_sequences':input_sequences,'causal_input_receipts':True}
                    if args.voice:
                        result['audio_chunks'] = voice.audio_chunks(raw)
                elif request['method'] == 'poll' and args.model=='moss':
                    outputs=[]
                    deadline=time.monotonic()+.5
                    while time.monotonic()<deadline and (tagged:=ingress.poll()) is not None:
                        text,sequence,produced_ns,generated=tagged
                        outputs.append(dict(text=text,input_seq=sequence,produced_ns=produced_ns,
                                            model_generated=generated,frame_seq=ingress.last_output_frame_seq))
                    result=dict(outputs=outputs,consumed_input_seq=ingress.consumed_seq,
                        consumed_frame_seq=ingress.consumed_frame_seq,active=session.active,
                        native_input_received_ns=ingress.received_ns,input_consumed_ns=ingress.consumed_ns)
                elif request['method'] in {'close','reset'}:
                    if args.model == 'moss' and session is not None:
                        session.close(timeout=30)
                    session=None
                    result = {}
                else:
                    raise ValueError('unknown worker method')
            response = {'id': request['id'], 'result': result}
        except Exception as exc:
            traceback.print_exc(file=sys.stderr)
            causes=[]
            cause=exc
            while cause is not None:
                causes.append(f'{type(cause).__name__}: {cause}')
                cause=cause.__cause__
            response = {'id': request['id'], 'error': ' <- '.join(causes)}
        print('@@L1@@' + json.dumps(response, default=str), flush=True)
        if request['method'] == 'close':
            break


if __name__ == '__main__':
    main()
