"""Install a pinned local CPU embedding runtime and public model assets only.

No workbench database, conversation, credentials or private documents are read.
"""
from __future__ import annotations
if __name__ == '__main__':  # run by path: the other module folders (see mw_paths.py) become importable
    import sys as _sys, pathlib as _pathlib; _sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
    import mw_paths  # noqa: E402,F401
import concurrent.futures
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[2]
MODEL_ID = 'sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2'
REVISION = 'ae06c001a2546bef168b9bf8f570ccb1a16aaa27'
sys.path.insert(0, str(ROOT))
import local_settings
DEFAULT_MODEL_DIR = local_settings.data_dir() / 'models' / 'paraphrase-multilingual-MiniLM-L12-v2-onnx-int8'
DEPENDENCY_DIR = ROOT / 'vendor' / 'semantic'
ASSETS = {
    'model.onnx': ('onnx/model_quint8_avx2.onnx', 118453870, '98a01d88b7de996cdea58c32ca71208c09968d143798814b2ea09d3439dc334f'),
    'tokenizer.json': ('tokenizer.json', 9081518, '2c3387be76557bd40970cec13153b3bbf80407865484b209e655e5e4729076b8'),
}
PACKAGES = ['onnxruntime==1.31.0', 'tokenizers==0.23.3', 'numpy==2.5.4']


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def download(directory, local, remote, size, sha):
    target = directory / local
    if target.is_file() and target.stat().st_size == size and digest(target) == sha:
        return {'path': local, 'bytes': size, 'sha256': sha}
    if target.exists():
        raise ValueError('Existing model asset differs from the pinned checksum; preserve and inspect it before replacing.')
    temporary = directory / (local + '.' + uuid.uuid4().hex + '.partial')
    url = f'https://huggingface.co/{MODEL_ID}/resolve/{REVISION}/{remote}'
    request = urllib.request.Request(url, headers={'User-Agent': 'ModelWorkbench-LocalEmbedding-Setup/1'})
    try:
        downloaded = 0
        with urllib.request.urlopen(request, timeout=60) as response, temporary.open('xb') as stream:
            while chunk := response.read(1024 * 1024):
                downloaded += len(chunk)
                if downloaded > size:
                    raise ValueError('Public model download exceeded its pinned size.')
                stream.write(chunk)
        if downloaded != size or digest(temporary) != sha:
            raise ValueError('Public model download checksum mismatch.')
        temporary.replace(target)
        return {'path': local, 'bytes': size, 'sha256': sha}
    finally:
        if temporary.exists(): temporary.unlink()


def install(model_dir=DEFAULT_MODEL_DIR, skip_dependencies=False):
    directory = Path(model_dir).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    if not skip_dependencies:
        DEPENDENCY_DIR.mkdir(parents=True, exist_ok=True)
        subprocess.run([sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check',
                        '--only-binary=:all:', '--no-compile', '--target', str(DEPENDENCY_DIR),
                        '--index-url', 'https://pypi.org/simple', *PACKAGES], check=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(download, directory, local, *values) for local, values in ASSETS.items()]
        files = [future.result() for future in futures]
    manifest = {'version': 1, 'model': MODEL_ID, 'revision': REVISION, 'dimension': 384,
                'max_tokens': 128, 'pooling': 'attention_mask_mean_then_l2', 'quantization': 'quint8_avx2',
                'license': 'Apache-2.0', 'assets': files,
                'sources': [f'https://huggingface.co/{MODEL_ID}/tree/{REVISION}',
                            'https://onnxruntime.ai/docs/api/python/api_summary.html'],
                'packages': PACKAGES, 'network_for_inference': False}
    temporary = directory / ('manifest.' + uuid.uuid4().hex + '.tmp')
    temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(directory / 'manifest.json')
    print(json.dumps({'installed': True, 'model_directory': str(directory),
                      'model_bytes': sum(row['bytes'] for row in files), 'public_assets_only': True}))


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model-dir', type=Path, default=DEFAULT_MODEL_DIR)
    parser.add_argument('--skip-dependencies', action='store_true')
    args = parser.parse_args()
    try: install(args.model_dir, args.skip_dependencies)
    except (OSError, ValueError, subprocess.SubprocessError):
        print('Local embedding setup did not complete; no private data was read or uploaded.', file=sys.stderr)
        raise SystemExit(1)
