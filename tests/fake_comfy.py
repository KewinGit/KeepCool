"""A small ComfyUI that runs in the test process and speaks the HTTP interface of the real one.

It is made to be believed in what the client depends on, which was read from the source of the real server:

- /prompt validates the workflow and refuses with status 400 and the same body (an "error" and the "node_errors" by node,
  each with type, message, details and extra_info), or accepts with the prompt id, the number and the node errors of the
  outputs it left out. A prompt id that is sent is kept, and a repeated one is NOT noticed: the job is queued again.
  The extra data that comes with a job, and its client id (which the server stores inside the extra data), come back in
  /queue and in /history.
- The queue has one worker. A job is in the queue, then in the running list, then in the history; the move from the
  running list to the history is one step, so that nothing can see the job in neither. /queue gives the pending jobs as
  the heap array of the real one does: not sorted. Each item is a list of number, id, workflow, extra data and outputs.
- The status messages of a job come in the real order and with the real fields: execution_start, execution_cached, then
  execution_success, or execution_error (node id and type, what was executed, exception type, message, traceback,
  current inputs and outputs) or execution_interrupted. A job that fails or is interrupted has status "error".
- /interrupt takes a prompt id and only stops that one if it is running; without an id it stops whatever runs. The
  flag is cleared when the next job starts.
- /view takes filename, subfolder and type (default "output"), refuses a name with ".." or a start with "/" with 400 and a
  subfolder that leaves its folder with 403. /upload/image is multipart, renames "a.png" to "a (1).png" if the file exists
  with other content, and answers with the existing name if the content is the same. /queue and /history accept
  clear and delete, /free is recorded, /system_stats and /object_info have the real shape. GET /history takes max_items
  and gives the newest that many entries, in the order of the history, as the real one does.
- Preview nodes save their files with type "temp".
- The saving nodes of sound (SaveAudio, SaveAudioMP3, SaveAudioOpus) write a file in the output folder and tell it under "audio" in the outputs
  of the node, where the real /history has it, and not under "images". The loaders of sound models list the files of SOUND_MODELS (sound_models
  on the instance); the checkpoints of Stable Audio are in models, which tests add the file to when they want the server to have it.

Where it lies:

- No node does real work: they are stubs, and what a Save node saves is a small picture (a few bytes of a FLAC, an Opus or an MP3 file for sound, which
  have their first bytes right and no audio in them). Only the node classes in NODES
  exist, with a smaller set of checks than the real validation (missing input, minimum, maximum, a value that is not in the
  list of choices, a link to a node that does not exist). Caching is by the node, its inputs and what feeds it.
- No web socket, no /api/jobs, no partial execution, no limit to the history, no sensitive keys in the extra data, no
  "asset" in the answer of an upload, /view ignores preview and channel. The texts of the messages are close, not the same.
- A real server never has a moment in which a job is in neither the queue nor the history. gap_s makes one, for a server
  that is not the real one (a proxy, an older version), so that the client can be shown to cope.
- It listens on 127.0.0.1 only, and answers each connection once and closes it.

Switches, all plain attributes, for the tests: delay (seconds a node takes), slow_answers (seconds before every answer),
gap_s, drop_after_taking (that many POSTs of a job are queued and then the connection is cut with no answer), hangups
(that many requests are cut before they are read), refuse (the next jobs are refused with this error), override
(path to the answer to give instead), ignore_interrupt_id (an older server), own_ids (an older server, which gives a job an id of its
own and not the one sent, and answers with that), whole_history (an older server, whose /history does not know max_items), comfyui_version (what /system_stats says), combo_style, gate (the node "Hold" runs until
it is set), and the methods restart(), enqueue() and stop(); go_dark() and come_back() make it stop listening on its port and listen there again, with all it had.
"""

from __future__ import annotations

import copy
import heapq
import json
import mimetypes
import posixpath
import socket
import threading
import time
import uuid
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from .pictures_for_tests import flac, opus, png

MODELS = ["alpha.safetensors", "beta.safetensors"]

#: The files of the models of sound that the fake has, by the kind of folder they are in, as the loaders of the real server list them.
SOUND_MODELS = {
    "diffusion_models": ["acestep_v1.5_xl_sft_bf16.safetensors", "acestep_v1.5_xl_turbo_bf16.safetensors"],
    "vae": ["ace_1.5_vae.safetensors"],
    "text_encoders": ["qwen_0.6b_ace15.safetensors", "qwen_4b_ace15.safetensors", "t5_base.safetensors"],
}

#: What the saving nodes of sound write: the extension, and the bytes that a file of that kind starts with.
AUDIO_FILES = {"SaveAudio": ".flac", "SaveAudioMP3": ".mp3", "SaveAudioOpus": ".opus"}

#: The node classes that exist: the inputs by name (a type, or "COMBO" with the name of the list of choices, with limits),
#: the types of the outputs, and whether the node is an output node.
NODES: "dict[str, dict]" = {
    "CheckpointLoaderSimple": {"required": {"ckpt_name": ("COMBO", {"choices": "models"})}, "outputs": ["MODEL", "CLIP", "VAE"], "output_node": False, "category": "loaders"},
    "EmptyLatentImage": {"required": {"width": ("INT", {"min": 16, "max": 16384}), "height": ("INT", {"min": 16, "max": 16384}), "batch_size": ("INT", {"min": 1, "max": 4096})}, "outputs": ["LATENT"], "output_node": False, "category": "latent"},
    "KSampler": {"required": {"model": ("MODEL", {}), "latent_image": ("LATENT", {}), "seed": ("INT", {"min": 0, "max": 2**63}), "steps": ("INT", {"min": 1, "max": 10000})}, "outputs": ["IMAGE"], "output_node": False, "category": "sampling"},
    "LoadImage": {"required": {"image": ("COMBO", {"choices": "inputs"})}, "outputs": ["IMAGE", "MASK"], "output_node": False, "category": "image"},
    "Explode": {"required": {"how": ("COMBO", {"choices": ["error", "oom"]})}, "outputs": ["IMAGE"], "output_node": False, "category": "test"},
    "SaveImage": {"required": {"images": ("IMAGE", {}), "filename_prefix": ("STRING", {})}, "outputs": [], "output_node": True, "category": "image"},
    "PreviewImage": {"required": {"images": ("IMAGE", {})}, "outputs": [], "output_node": True, "category": "image"},
    "Hold": {"required": {}, "outputs": [], "output_node": True, "category": "test"},
    # The nodes of the workflows of sound, with the inputs that matter to KeepCool (the loaders, the numbers, the choices): the rest is as the real ones.
    "UNETLoader": {"required": {"unet_name": ("COMBO", {"choices": "diffusion_models"}), "weight_dtype": ("COMBO", {"choices": ["default", "fp8_e4m3fn"]})}, "outputs": ["MODEL"], "output_node": False, "category": "advanced/loaders"},
    "VAELoader": {"required": {"vae_name": ("COMBO", {"choices": "vae"})}, "outputs": ["VAE"], "output_node": False, "category": "loaders"},
    "DualCLIPLoader": {"required": {"clip_name1": ("COMBO", {"choices": "text_encoders"}), "clip_name2": ("COMBO", {"choices": "text_encoders"}), "type": ("COMBO", {"choices": ["sdxl", "flux", "ace"]})}, "outputs": ["CLIP"], "output_node": False, "category": "advanced/loaders"},
    "CLIPLoader": {"required": {"clip_name": ("COMBO", {"choices": "text_encoders"}), "type": ("COMBO", {"choices": ["stable_diffusion", "stable_audio", "ace"]})}, "outputs": ["CLIP"], "output_node": False, "category": "advanced/loaders"},
    "CLIPTextEncode": {"required": {"text": ("STRING", {}), "clip": ("CLIP", {})}, "outputs": ["CONDITIONING"], "output_node": False, "category": "conditioning"},
    "TextEncodeAceStepAudio1.5": {
        "required": {"clip": ("CLIP", {}), "tags": ("STRING", {}), "lyrics": ("STRING", {}), "seed": ("INT", {"min": 0, "max": 2**64 - 1}), "bpm": ("INT", {"min": 10, "max": 300}), "duration": ("FLOAT", {"min": 0.0, "max": 2000.0}),
                     "timesignature": ("COMBO", {"choices": ["2", "3", "4", "6"]}), "keyscale": ("COMBO", {"choices": [f"{root} {quality}" for quality in ("major", "minor") for root in ("C", "D", "E", "F", "G", "A", "B")]})},
        "outputs": ["CONDITIONING"], "output_node": False, "category": "conditioning",
    },
    "ConditioningZeroOut": {"required": {"conditioning": ("CONDITIONING", {})}, "outputs": ["CONDITIONING"], "output_node": False, "category": "advanced/conditioning"},
    "ConditioningStableAudio": {"required": {"positive": ("CONDITIONING", {}), "negative": ("CONDITIONING", {}), "seconds_start": ("FLOAT", {"min": 0.0, "max": 1000.0}), "seconds_total": ("FLOAT", {"min": 0.0, "max": 1000.0})}, "outputs": ["CONDITIONING", "CONDITIONING"], "output_node": False, "category": "conditioning"},
    "EmptyAceStep1.5LatentAudio": {"required": {"seconds": ("FLOAT", {"min": 1.0, "max": 1000.0}), "batch_size": ("INT", {"min": 1, "max": 4096})}, "outputs": ["LATENT"], "output_node": False, "category": "latent/audio"},
    "EmptyLatentAudio": {"required": {"seconds": ("FLOAT", {"min": 1.0, "max": 1000.0}), "batch_size": ("INT", {"min": 1, "max": 4096})}, "outputs": ["LATENT"], "output_node": False, "category": "latent/audio"},
    "ModelSamplingAuraFlow": {"required": {"model": ("MODEL", {}), "shift": ("FLOAT", {"min": 0.0, "max": 100.0})}, "outputs": ["MODEL"], "output_node": False, "category": "advanced/model"},
    "VAEDecodeAudio": {"required": {"samples": ("LATENT", {}), "vae": ("VAE", {})}, "outputs": ["AUDIO"], "output_node": False, "category": "latent/audio"},
    "SaveAudio": {"required": {"audio": ("AUDIO", {}), "filename_prefix": ("STRING", {})}, "outputs": [], "output_node": True, "category": "audio"},
    "SaveAudioMP3": {"required": {"audio": ("AUDIO", {}), "filename_prefix": ("STRING", {})}, "outputs": [], "output_node": True, "category": "audio"},
    "SaveAudioOpus": {"required": {"audio": ("AUDIO", {}), "filename_prefix": ("STRING", {})}, "outputs": [], "output_node": True, "category": "audio"},
}

#: What the sampler takes besides what the first tests needed. Each is checked when it is in a workflow and left out of the answers otherwise, so that the workflows of
#: the earlier tests, which do not have them, stay valid; the workflows of sound have all of them.
KSAMPLER_CHOICES = {
    "sampler_name": ("COMBO", {"choices": ["euler", "dpmpp_2m", "dpmpp_3m_sde_gpu"]}),
    "scheduler": ("COMBO", {"choices": ["simple", "karras", "exponential", "normal"]}),
    "cfg": ("FLOAT", {"min": 0.0, "max": 100.0}),
    "denoise": ("FLOAT", {"min": 0.0, "max": 1.0}),
}
NODES["KSampler"]["optional"] = KSAMPLER_CHOICES

OOM_TYPE = "torch.OutOfMemoryError"


class _Abandoned(Exception):
    """The server was restarted while a job ran: the job vanishes with the rest."""


def _now_ms() -> int:
    return int(time.time() * 1000)


def _natural(text: str) -> "list[Any]":
    import re

    return [(0, int(part)) if part.isdigit() else (1, part) for part in re.split(r"(\d+)", text)]


class FakeComfy:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.wake = threading.Condition(self.lock)
        self.delay = 0.0
        self.slow_answers = 0.0
        self.gap_s = 0.0
        self.drop_after_taking = 0
        self.hangups = 0
        self.refuse: "dict | None" = None
        self.override: "dict[str, tuple]" = {}
        self.ignore_interrupt_id = False
        self.own_ids = False
        self.whole_history = False
        self.comfyui_version = "0.4.2"
        self.combo_style = "list"
        self.gate = threading.Event()
        self.vram_total = 25769803776  # bytes of video memory that /system_stats says
        self.other_use = 1769803776  # bytes that other programs use of it
        self.loaded_idle = 0  # of those, the bytes that nothing uses now: they are in torch_vram_free, and in vram_free with it
        self.loaded = 0  # bytes that the server itself holds for the models it keeps loaded: its vram_free leaves them out, as the real one does, and torch_vram_total is what it holds
        self.models = list(MODELS)
        self.sound_models: "dict[str, list[str]]" = {name: list(files) for name, files in SOUND_MODELS.items()}
        self.files: "dict[tuple[str, str, str], bytes]" = {}
        self.requests: "list[tuple[str, str]]" = []
        self.interrupts: "list[Any]" = []
        self.free_calls: "list[dict]" = []
        self.executions: "list[str]" = []
        self._closed = False
        self._reset()
        self._http = ThreadingHTTPServer(("127.0.0.1", 0), _handler_for(self))
        self._http.daemon_threads = True
        self.port = self._http.server_address[1]
        self.address = f"http://127.0.0.1:{self.port}"
        self._threads = [threading.Thread(target=self._http.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True), threading.Thread(target=self._work, daemon=True)]
        for thread in self._threads:
            thread.start()

    def _reset(self) -> None:
        self.generation = 0 if not hasattr(self, "generation") else self.generation + 1
        self.heap: "list[tuple]" = []
        self.running: "dict[int, tuple]" = {}
        self.history: "dict[str, dict]" = {}
        self.cache: "dict[str, Any]" = {}
        self.number = 0
        self.counter = 0
        self.interrupt_flag = False

    # ---- what the tests do to it

    def stop(self) -> None:
        """Stops answering and frees the port: a connection to it is refused from now on."""
        with self.wake:
            self._closed = True
            self.generation += 1
            self.wake.notify_all()
        self._http.shutdown()
        self._http.server_close()

    def go_dark(self) -> None:
        """Stops listening, as a server that was shut down does, and keeps everything else: its models, its history and its port, so that come_back() is the same server again.

        A connection is refused from now on. The worker goes on, so a job that was running ends and goes into the history.
        """
        self._http.shutdown()
        self._http.server_close()

    def come_back(self) -> None:
        """Listens again on the port it had, as a server that was started again does."""
        self._http = ThreadingHTTPServer(("127.0.0.1", self.port), _handler_for(self))
        self._http.daemon_threads = True
        threading.Thread(target=self._http.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def restart(self) -> None:
        """The server forgets the queue, the running job and the history, as when its process is started again."""
        with self.wake:
            self._reset()
            self.wake.notify_all()

    def enqueue(self, workflow: dict, *, client_id: "str | None" = None, extra: "dict | None" = None, front: bool = False) -> str:
        """Queues a job as another client of the server would, with no HTTP: the id of the job, or a ValueError with the refusal."""
        job = str(uuid.uuid4())
        status, body = self._accept({"prompt": workflow, "prompt_id": job, **({"client_id": client_id} if client_id else {}), "extra_data": dict(extra or {}), **({"front": True} if front else {})})
        if status != 200:
            raise ValueError(body)
        return job

    def put_file(self, place: str, subfolder: str, name: str, content: bytes) -> None:
        self.files[(place, subfolder, name)] = content

    # ---- the queue

    def _accept(self, data: dict) -> "tuple[int, dict]":
        with self.wake:
            if "number" in data:
                number = float(data["number"])
            else:
                number = self.number
                if data.get("front"):
                    number = -number
                self.number += 1
            if "prompt" not in data:
                return 400, {"error": {"type": "no_prompt", "message": "No prompt provided", "details": "No prompt provided", "extra_info": {}}, "node_errors": {}}
            prompt = data["prompt"]
            job = str(uuid.uuid4()) if self.own_ids or "prompt_id" not in data else str(data["prompt_id"])
            if self.refuse is not None:
                return 400, copy.deepcopy(self.refuse)
            valid, error, outputs, node_errors = self._validate(prompt)
            extra = data.get("extra_data", {})
            if "client_id" in data:
                extra["client_id"] = data["client_id"]
            if not valid:
                return 400, {"error": error, "node_errors": node_errors}
            extra["create_time"] = _now_ms()
            heapq.heappush(self.heap, (number, job, prompt, extra, outputs))
            self.wake.notify_all()
            return 200, {"prompt_id": job, "number": number, "node_errors": node_errors}

    def _choices(self, spec: dict) -> "list[str]":
        choices = spec["choices"]
        if choices == "models":
            return list(self.models)
        if choices == "inputs":
            return sorted(name for (place, _, name) in self.files if place == "input")
        if isinstance(choices, str):
            return list(self.sound_models[choices])
        return list(choices)

    def _validate(self, prompt: Any) -> "tuple[bool, Any, list[str], dict]":
        outputs = []
        for node_id, node in prompt.items():
            if "class_type" not in node:
                title = node.get("_meta", {}).get("title")
                return False, {"type": "missing_node_type", "message": f"Node '{title or f'ID #{node_id}'}' has no class_type. The workflow may be corrupted or a custom node is missing.", "details": f"Node ID '#{node_id}'", "extra_info": {"node_id": node_id, "class_type": None, "node_title": title}}, [], {}
            kind = NODES.get(node["class_type"])
            if kind is None:
                title = node.get("_meta", {}).get("title", node["class_type"])
                return False, {"type": "missing_node_type", "message": f"Node '{title}' not found. The custom node may not be installed.", "details": f"Node ID '#{node_id}'", "extra_info": {"node_id": node_id, "class_type": node["class_type"], "node_title": title}}, [], {}
            if kind["output_node"]:
                outputs.append(node_id)
        if not outputs:
            return False, {"type": "prompt_no_outputs", "message": "Prompt has no outputs", "details": "", "extra_info": {}}, [], {}
        good, failures, node_errors, checked = [], [], {}, {}
        for output in outputs:
            ok, reasons = self._validate_node(prompt, output, checked, [])
            if ok:
                good.append(output)
                continue
            failures.append(reasons)
            for node_id, (valid, found) in checked.items():
                if not valid and found:
                    entry = node_errors.setdefault(node_id, {"errors": found, "dependent_outputs": [], "class_type": prompt[node_id]["class_type"]})
                    entry["dependent_outputs"].append(output)
        if not good:
            lines = [f"{each['message']}: {each['details']}" for reasons in failures for each in reasons]
            return False, {"type": "prompt_outputs_failed_validation", "message": "Prompt outputs failed validation", "details": "\n".join(lines), "extra_info": {}}, [], node_errors
        return True, None, good, node_errors

    def _validate_node(self, prompt: dict, node_id: str, checked: dict, visiting: list) -> "tuple[bool, list]":
        if node_id in checked:
            return checked[node_id]
        node = prompt[node_id]
        errors, valid = [], True
        wanted = list(NODES[node["class_type"]]["required"].items()) + [(name, each) for name, each in NODES[node["class_type"]].get("optional", {}).items() if name in node["inputs"]]
        for name, (kind, spec) in wanted:
            info = [kind, spec]
            if name not in node["inputs"]:  # only a required input can be missing: the optional ones are in wanted when they are there
                errors.append({"type": "required_input_missing", "message": "Required input is missing", "details": name, "extra_info": {"input_name": name}})
                continue
            value = node["inputs"][name]
            if isinstance(value, list):
                if len(value) != 2 or not isinstance(value[0], str) or value[0] not in prompt:
                    errors.append({"type": "bad_linked_input", "message": "Bad linked input, must be a length-2 list of [node_id, slot_index]", "details": name, "extra_info": {"input_name": name, "input_config": info, "received_value": value}})
                    continue
                if value[0] in visiting or value[0] == node_id:
                    errors.append({"type": "dependency_cycle", "message": "The workflow has a cycle", "details": name, "extra_info": {"input_name": name}})
                    continue
                ok, _ = self._validate_node(prompt, value[0], checked, visiting + [node_id])
                valid = valid and ok
                continue
            if kind in ("INT", "FLOAT"):
                try:
                    value = int(value) if kind == "INT" else float(value)
                except (TypeError, ValueError) as error:
                    errors.append({"type": "invalid_input_type", "message": f"Failed to convert an input value to a {kind} value", "details": f"{name}, {value}, {error}", "extra_info": {"input_name": name, "input_config": info, "received_value": value, "exception_message": str(error)}})
                    continue
                if "min" in spec and value < spec["min"]:
                    errors.append({"type": "value_smaller_than_min", "message": f"Value {value} smaller than min of {spec['min']}", "details": name, "extra_info": {"input_name": name, "input_config": info, "received_value": value}})
                elif "max" in spec and value > spec["max"]:
                    errors.append({"type": "value_bigger_than_max", "message": f"Value {value} bigger than max of {spec['max']}", "details": name, "extra_info": {"input_name": name, "input_config": info, "received_value": value}})
            elif kind == "COMBO":
                choices = self._choices(spec)
                if value not in choices:
                    shown = f"(list of length {len(choices)})" if len(choices) > 20 else str(choices)
                    errors.append({"type": "value_not_in_list", "message": "Value not in list", "details": f"{name}: {value!r} not in {shown}", "extra_info": {"input_name": name, "input_config": None if len(choices) > 20 else info, "received_value": value}})
        result = (valid and not errors, errors)
        checked[node_id] = result
        return result

    # ---- the worker

    def _work(self) -> None:
        while True:
            with self.wake:
                while not self.heap and not self._closed:
                    self.wake.wait(0.05)
                if self._closed:
                    return
                item = heapq.heappop(self.heap)
                number = self.counter
                self.counter += 1
                self.running[number] = copy.deepcopy(item)
                generation = self.generation
                self.interrupt_flag = False
            try:
                self._execute(item, number, generation)
            except _Abandoned:
                continue

    def _step(self, seconds: float, generation: int) -> bool:
        """Waits, in small steps; true if the job was interrupted meanwhile. Gives up if the server was restarted."""
        end = time.monotonic() + seconds
        while True:
            if self.generation != generation:
                raise _Abandoned
            if self.interrupt_flag:
                return True
            if time.monotonic() >= end:
                return False
            time.sleep(min(0.005, max(end - time.monotonic(), 0)))

    def _execute(self, item: tuple, number: int, generation: int) -> None:
        _, job, prompt, extra, outputs = item
        messages: "list[list]" = []

        def add(event: str, data: dict) -> None:
            messages.append([event, {**data, "timestamp": _now_ms()}])

        add("execution_start", {"prompt_id": job})
        order, seen = [], set()

        def visit(node_id: str) -> None:
            if node_id in seen:
                return
            seen.add(node_id)
            for value in prompt[node_id]["inputs"].values():
                if isinstance(value, list) and len(value) == 2 and isinstance(value[0], str) and value[0] in prompt:
                    visit(value[0])
            order.append(node_id)

        for output in sorted(outputs, key=_natural):
            visit(output)
        signatures: "dict[str, str]" = {}

        def signature(node_id: str) -> str:
            if node_id not in signatures:
                node = prompt[node_id]
                inputs = {name: (signature(value[0]) if isinstance(value, list) and len(value) == 2 and value[0] in prompt else value) for name, value in node["inputs"].items()}
                signatures[node_id] = json.dumps([node["class_type"], inputs], sort_keys=True)
            return signatures[node_id]

        add("execution_cached", {"nodes": [node_id for node_id in order if signature(node_id) in self.cache], "prompt_id": job})
        ui: "dict[str, dict]" = {}
        executed: "list[str]" = []
        success = True
        self.executions.append(job)
        for node_id in order:
            node = prompt[node_id]
            kind = node["class_type"]
            cached = signature(node_id) in self.cache
            if cached:
                if self.cache[signature(node_id)]:
                    ui[node_id] = self.cache[signature(node_id)]
                continue
            if self._step(self.delay if self.delay else 0, generation):
                add("execution_interrupted", {"prompt_id": job, "node_id": node_id, "node_type": kind, "executed": list(executed)})
                success = False
                break
            if kind == "Hold":
                while not self.gate.is_set():
                    if self._step(0.005, generation):
                        break
                if self.interrupt_flag:
                    add("execution_interrupted", {"prompt_id": job, "node_id": node_id, "node_type": kind, "executed": list(executed)})
                    success = False
                    break
            if kind == "Explode":
                oom = node["inputs"]["how"] == "oom"
                text = "CUDA out of memory. Tried to allocate 2.00 GiB" if oom else "the node did not like its input"
                tips = "This error means you ran out of memory on your GPU.\n\nTIPS: If the workflow worked before you might have accidentally set the batch_size to a large number." if oom else ""
                add("execution_error", {"prompt_id": job, "node_id": node_id, "node_type": kind, "executed": list(executed), "exception_message": f"{text}\n{tips}", "exception_type": OOM_TYPE if oom else "RuntimeError",
                                        "traceback": ['  File "node.py", line 1, in run\n'], "current_inputs": {k: [v] for k, v in node["inputs"].items()}, "current_outputs": []})
                success = False
                break
            found = self._run(kind, node, job)
            if found:
                ui[node_id] = found
            self.cache[signature(node_id)] = found
            executed.append(node_id)
        else:
            add("execution_success", {"prompt_id": job})
        if self.generation != generation:
            raise _Abandoned
        entry = {"prompt": [item[0], job, prompt, extra, outputs], "outputs": ui, "status": {"status_str": "success" if success else "error", "completed": success, "messages": messages},
                 "meta": {node_id: {"node_id": node_id, "display_node": node_id, "parent_node": None, "real_node_id": node_id} for node_id in ui}}
        with self.wake:
            if self.generation != generation:
                raise _Abandoned
            self.running.pop(number, None)
            if not self.gap_s:
                self.history[job] = entry
        if self.gap_s:
            time.sleep(self.gap_s)
            with self.wake:
                if self.generation != generation:
                    raise _Abandoned
                self.history[job] = entry

    def _run(self, kind: str, node: dict, job: str) -> "dict | None":
        """What a node does: the Save and Preview nodes put a small picture in the files and say so, as the real ones do."""
        if kind in AUDIO_FILES:
            return self._save_audio(kind, node)
        if kind not in ("SaveImage", "PreviewImage"):
            return None
        with self.lock:
            place = "output" if kind == "SaveImage" else "temp"
            prefix = node["inputs"].get("filename_prefix", "ComfyUI") if kind == "SaveImage" else "ComfyUI_temp_" + job[:5]
            subfolder, base = posixpath.split(str(prefix))
            taken = [name for (kind_of_place, folder, name) in self.files if kind_of_place == place and folder == subfolder and name.startswith(base + "_")]
            counter = len(taken) + 1
            name = f"{base}_{counter:05}_.png"
            self.files[(place, subfolder, name)] = png(bytes([(counter * 40) % 256, 80, 160, 255]))
            return {"images": [{"filename": name, "subfolder": subfolder, "type": place}]}

    def _save_audio(self, kind: str, node: dict) -> dict:
        """What a saving node of sound does: a file in the output folder, named from the prefix and a counter as the real one does, and its entry under
        "audio" in the outputs of the node, which is where a sound is told in /history (a picture is under "images")."""
        extension = AUDIO_FILES[kind]
        with self.lock:
            subfolder, base = posixpath.split(str(node["inputs"].get("filename_prefix", "ComfyUI")))
            counter = len([name for (place, folder, name) in self.files if place == "output" and folder == subfolder and name.startswith(base + "_")]) + 1
            name = f"{base}_{counter:05}_{extension}"
            content = flac() if extension == ".flac" else opus() if extension == ".opus" else b"ID3\x04\0\0\0\0\0\0" + bytes(64)
            self.files[("output", subfolder, name)] = content
            return {"audio": [{"filename": name, "subfolder": subfolder, "type": "output"}]}

    # ---- the answers

    def _queue_body(self) -> dict:
        with self.lock:
            return {"queue_running": [list(item) for item in self.running.values()], "queue_pending": [list(item) for item in self.heap]}

    def _node_info(self, name: str) -> dict:
        kind = NODES[name]
        sections: "dict[str, dict]" = {}
        for section in ("required", "optional"):
            found = {}
            for field_name, (type_name, spec) in kind.get(section, {}).items():
                if type_name == "COMBO":
                    choices = self._choices(spec)
                    found[field_name] = [choices] if self.combo_style == "list" else ["COMBO", {"options": choices}]
                else:
                    found[field_name] = [type_name, {k: v for k, v in spec.items()}]
            if found or section == "required":
                sections[section] = found
        return {"input": sections, "input_order": {section: list(found) for section, found in sections.items()}, "is_input_list": False, "output": kind["outputs"], "output_is_list": [False] * len(kind["outputs"]),
                "output_name": kind["outputs"], "name": name, "display_name": name, "description": "", "python_module": "nodes", "category": kind["category"], "output_node": kind["output_node"]}

    def _system_stats(self) -> dict:
        # As ComfyUI says them: torch_vram_total is what torch reserved, torch_vram_free the part of it that nothing uses, and vram_free the free memory of the card
        # plus that part. A server that holds models it does not use now (loaded_idle) shows them in both.
        active = max(0, self.loaded - self.loaded_idle)
        return {"system": {"os": "win32", "ram_total": 34359738368, "ram_free": 20000000000, "comfyui_version": self.comfyui_version, "required_frontend_version": "1.0.0", "installed_templates_version": "1.0.0",
                           "required_templates_version": "1.0.0", "python_version": "3.12.0", "pytorch_version": "2.8.0", "embedded_python": False, "argv": ["server"]},
                "devices": [{"name": "cuda:0 Fake GPU : native", "type": "cuda", "index": 0, "vram_total": self.vram_total, "vram_free": max(0, self.vram_total - self.other_use - active), "torch_vram_total": self.loaded, "torch_vram_free": self.loaded - active}]}

    def _upload(self, content_type: str, body: bytes) -> "tuple[int, bytes, str]":
        message = BytesParser(policy=policy.HTTP).parsebytes(b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + body)
        fields: "dict[str, Any]" = {}
        for part in message.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if part.get_filename() is not None:
                fields[name] = (part.get_filename(), part.get_payload(decode=True))
            else:
                fields[name] = part.get_content()
        image = fields.get("image")
        place = fields.get("type") or "input"
        if not isinstance(image, tuple) or not image[0] or place not in ("input", "output", "temp"):
            return 400, b"", "text/plain"
        filename, content = image
        subfolder = fields.get("subfolder", "")
        clean = posixpath.normpath(posixpath.join(subfolder or ".", filename))
        if clean.startswith("..") or clean.startswith("/") or "\\" in filename:
            return 400, b"", "text/plain"
        with self.lock:
            if str(fields.get("overwrite")) not in ("true", "1"):
                stem, dot, extension = filename.rpartition(".")
                if not dot:
                    stem, extension = filename, ""
                suffix = "." + extension if extension else ""
                i = 1
                while (place, subfolder, filename) in self.files:
                    if self.files[(place, subfolder, filename)] == content:
                        break
                    filename = f"{stem} ({i}){suffix}"
                    i += 1
            self.files.setdefault((place, subfolder, filename), content)
            if str(fields.get("overwrite")) in ("true", "1"):
                self.files[(place, subfolder, filename)] = content
        return 200, json.dumps({"name": filename, "subfolder": subfolder, "type": place}).encode(), "application/json"

    def _view(self, query: dict) -> "tuple[int, bytes, str]":
        if "filename" not in query:
            return 404, b"", "text/plain"
        filename = query["filename"][0]
        if filename.startswith("/") or ".." in filename:
            return 400, b"", "text/plain"
        place = query.get("type", ["output"])[0]
        if place not in ("input", "output", "temp"):
            return 400, b"", "text/plain"
        subfolder = query.get("subfolder", [""])[0]
        joined = posixpath.normpath(posixpath.join("root", subfolder))
        if joined != "root" and not joined.startswith("root/"):
            return 403, b"", "text/plain"
        subfolder = joined[5:].lstrip("/") if "subfolder" in query else ""
        content = self.files.get((place, subfolder, posixpath.basename(filename)))
        if content is None:
            return 404, b"", "text/plain"
        return 200, content, mimetypes.guess_type(filename)[0] or "application/octet-stream"

    def _history_body(self, job: "str | None", max_items: "int | None" = None) -> dict:
        with self.lock:
            if job is None:
                kept = list(self.history.items())
                if max_items is not None and not self.whole_history:  # the newest, as get_history() of the real one gives them: it starts at the length less max_items
                    kept = kept[max(0, len(kept) - max_items):]
                return copy.deepcopy(dict(kept))
            return {job: copy.deepcopy(self.history[job])} if job in self.history else {}

    def _post(self, path: str, data: Any) -> "tuple[int, bytes, str]":
        ok = (200, b"", "text/plain")
        if path == "/queue":
            with self.wake:
                if data.get("clear"):
                    self.heap = []
                for job in data.get("delete", []):
                    for i, entry in enumerate(self.heap):
                        if entry[1] == job:
                            self.heap.pop(i)
                            heapq.heapify(self.heap)
                            break
            return ok
        if path == "/history":
            with self.lock:
                if data.get("clear"):
                    self.history = {}
                for job in data.get("delete", []):
                    self.history.pop(job, None)
            return ok
        if path == "/interrupt":
            job = data.get("prompt_id")
            with self.lock:
                self.interrupts.append(job)
                if job and not self.ignore_interrupt_id:
                    if any(item[1] == job for item in self.running.values()):
                        self.interrupt_flag = True
                else:
                    self.interrupt_flag = True
            return ok
        if path == "/free":
            self.free_calls.append(data)
            return ok
        return 404, b"", "text/plain"


def _handler_for(fake: FakeComfy) -> type:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def _cut(self) -> None:
            self.close_connection = True
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        def _send(self, status: int, body: bytes, kind: str = "application/json", headers: "dict | None" = None) -> None:
            if fake.slow_answers:
                time.sleep(fake.slow_answers)
            try:
                self.send_response(status)
                self.send_header("Content-Type", kind)
                for name, value in (headers or {}).items():
                    if name == "X-No-Length":
                        continue
                    self.send_header(name, value)
                if not (headers and "X-No-Length" in headers):
                    self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except OSError:
                pass

        def _json(self, status: int, value: Any) -> None:
            self._send(status, json.dumps(value).encode())

        def _begin(self) -> "tuple[str, dict] | None":
            parts = urlsplit(self.path)
            with fake.lock:
                fake.requests.append((self.command, unquote(parts.path)))
                if fake.hangups > 0:
                    fake.hangups -= 1
                    self._cut()
                    return None
            return unquote(parts.path), parse_qs(parts.query)

        def _overridden(self, path: str) -> bool:
            answer = fake.override.get(path)
            if answer is None:
                return False
            self._send(answer[0], answer[1], "application/json", answer[2] if len(answer) > 2 else None)
            return True

        def do_GET(self) -> None:
            begun = self._begin()
            if begun is None:
                return
            path, query = begun
            if self._overridden(path):
                return
            if path == "/system_stats":
                self._json(200, fake._system_stats())
            elif path == "/queue":
                self._json(200, fake._queue_body())
            elif path == "/history":
                self._json(200, fake._history_body(None, int(query["max_items"][0]) if "max_items" in query else None))
            elif path.startswith("/history/"):
                self._json(200, fake._history_body(path[len("/history/"):]))
            elif path == "/object_info":
                self._json(200, {name: fake._node_info(name) for name in NODES})
            elif path.startswith("/object_info/"):
                name = path[len("/object_info/"):]
                self._json(200, {name: fake._node_info(name)} if name in NODES else {})
            elif path == "/view":
                status, body, kind = fake._view(query)
                self._send(status, body, kind)
            else:
                self._send(404, b"", "text/plain")

        def do_POST(self) -> None:
            begun = self._begin()
            if begun is None:
                return
            path, _ = begun
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length)
            if self._overridden(path):
                return
            if path == "/upload/image":
                status, answer, kind = fake._upload(self.headers.get("Content-Type", ""), body)
                self._send(status, answer, kind)
                return
            try:
                data = json.loads(body.decode("utf-8")) if body else {}
                if not isinstance(data, dict):
                    raise ValueError("not an object")
            except ValueError:
                if path == "/interrupt":
                    data = {}
                else:
                    self._send(500, b"", "text/plain")
                    return
            if path == "/prompt":
                try:
                    status, answer = fake._accept(data)
                except (AttributeError, TypeError, KeyError):
                    self._send(500, b"", "text/plain")
                    return
                with fake.lock:
                    drop = status == 200 and fake.drop_after_taking > 0
                    if drop:
                        fake.drop_after_taking -= 1
                if drop:
                    self._cut()
                    return
                self._json(status, answer)
                return
            status, answer, kind = fake._post(path, data)
            self._send(status, answer, kind)

    return Handler
