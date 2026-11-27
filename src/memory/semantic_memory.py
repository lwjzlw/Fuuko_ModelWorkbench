"""Local-only multilingual ONNX embeddings and scoped SQLite vector retrieval.

No networking APIs are used here. Public assets are installed separately by
setup_semantic_memory.py. Search never calls LongMemory.search or runs indexing.
"""
from __future__ import annotations
from array import array
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import struct
import sys
import threading
import time
import memory_lifecycle as lifecycle

ROOT = Path(__file__).resolve().parents[2]
MODEL_FOLDER = 'paraphrase-multilingual-MiniLM-L12-v2-onnx-int8'
MODEL_ID = 'sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2'
REVISION = 'ae06c001a2546bef168b9bf8f570ccb1a16aaa27'
ASSETS = {'model.onnx': (118453870, '98a01d88b7de996cdea58c32ca71208c09968d143798814b2ea09d3439dc334f'),
          'tokenizer.json': (9081518, '2c3387be76557bd40970cec13153b3bbf80407865484b209e655e5e4729076b8')}
ALGORITHM = 'minilm-mask-mean-l2-token96-stride72-v1'
_CACHE = {}
_CACHE_LOCK = threading.Lock()


class SemanticUnavailable(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class SemanticCancelled(Exception):
    pass


def _cancel(event):
    if event is not None and event.is_set():
        raise SemanticCancelled('本地向量任务已取消。')


def _bounded_int(value, low, high, name):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(name + ' 超出允许范围。')


def _plain(title, content):
    # Defense in depth for older indexes created before redaction was added.
    from native_tools import SECRET_PATTERN
    return (SECRET_PATTERN.sub('[疑似凭据已隐藏]', title),
            SECRET_PATTERN.sub('[疑似凭据已隐藏]', content))


def _digest(title, content):
    return hashlib.sha256((title + '\x00' + content).encode('utf-8')).hexdigest()


def _vector(value, dimension):
    if not isinstance(value, (list, tuple, array)) or len(value) != dimension:
        raise SemanticUnavailable('vector_dimension', '本地向量维度无效，未使用该索引。')
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in value):
        raise SemanticUnavailable('vector_invalid', '本地向量包含无效数值，未使用该索引。')
    norm = math.sqrt(sum(v*v for v in value))
    if not math.isfinite(norm) or norm < 1e-12:
        raise SemanticUnavailable('vector_invalid', '本地向量长度无效，未使用该索引。')
    return [float(v/norm) for v in value]


class LocalEmbedder:
    """A process-cached CPU session; tokenizer and inference are serialized."""
    dimension = 384
    model = MODEL_ID

    def __init__(self, directory, fingerprint):
        dependency_dir = ROOT / 'vendor' / 'semantic'
        if str(dependency_dir) not in sys.path:
            sys.path.insert(0, str(dependency_dir))
        try:
            import numpy as np
            import onnxruntime as ort
            from tokenizers import Tokenizer
        except (ImportError, OSError):
            raise SemanticUnavailable('dependency_missing', '本地向量依赖不可用，请运行 src/memory/setup_semantic_memory.py。') from None
        self.np, self.ort, self.fingerprint = np, ort, fingerprint
        self.lock = threading.RLock()
        try:
            ort.disable_telemetry_events()
            options = ort.SessionOptions()
            options.intra_op_num_threads = 2
            options.inter_op_num_threads = 1
            options.log_severity_level = 4
            self.session = ort.InferenceSession(str(directory/'model.onnx'), sess_options=options,
                                                providers=['CPUExecutionProvider'])
            self.session.disable_fallback()
            self.tokenizer = Tokenizer.from_file(str(directory/'tokenizer.json'))
            self.tokenizer.enable_truncation(max_length=128)
            pad_id = self.tokenizer.token_to_id('<pad>')
            if pad_id is None: raise ValueError('missing padding token')
            self.tokenizer.enable_padding(length=128, pad_id=pad_id, pad_token='<pad>')
            self.chunk_tokenizer = Tokenizer.from_file(str(directory/'tokenizer.json'))
            self.chunk_tokenizer.no_truncation()
            self.chunk_tokenizer.no_padding()
            names = {item.name for item in self.session.get_inputs()}
            if not {'input_ids', 'attention_mask'} <= names or names - {'input_ids','attention_mask','token_type_ids'}:
                raise ValueError('unexpected ONNX inputs')
            self.inputs = names
        except Exception:
            raise SemanticUnavailable('model_load', '本地向量模型无法初始化，未启用语义检索。') from None

    def _lock(self, event):
        while not self.lock.acquire(timeout=0.05): _cancel(event)
        try: _cancel(event)
        except BaseException:
            self.lock.release()
            raise

    def chunks(self, text, cancel_event=None):
        _cancel(cancel_event)
        self._lock(cancel_event)
        try:
            encoded = self.chunk_tokenizer.encode(text, add_special_tokens=False)
            offsets = encoded.offsets
        finally: self.lock.release()
        result = []
        for position in range(0, len(offsets), 72):
            _cancel(cancel_event)
            end_token = min(position + 96, len(offsets))
            start, end = offsets[position][0], offsets[end_token-1][1]
            if end > start:
                result.append({'offset': start, 'end': end, 'text': text[start:end]})
            if end_token == len(offsets): break
        return result

    def embed(self, texts, cancel_event=None):
        if not isinstance(texts, list) or not texts or len(texts)>16 or any(not isinstance(t,str) or not t for t in texts):
            raise ValueError('本地向量批次必须包含1到16段非空文字。')
        self._lock(cancel_event)
        try:
            encodings = self.tokenizer.encode_batch(texts)
            np = self.np
            feed = {'input_ids':np.asarray([item.ids for item in encodings], dtype=np.int64),
                    'attention_mask':np.asarray([item.attention_mask for item in encodings], dtype=np.int64)}
            if 'token_type_ids' in self.inputs:
                feed['token_type_ids'] = np.asarray([item.type_ids for item in encodings], dtype=np.int64)
            run_options = self.ort.RunOptions()
            finished = threading.Event()
            timed_out = threading.Event()
            def monitor():
                deadline = time.monotonic()+30
                while not finished.wait(0.025):
                    if cancel_event is not None and cancel_event.is_set():
                        run_options.terminate = True
                        return
                    if time.monotonic() >= deadline:
                        timed_out.set(); run_options.terminate = True
                        return
            watcher = threading.Thread(target=monitor, daemon=True)
            watcher.start()
            try:
                output = self.session.run(None, feed, run_options)[0]
            except Exception:
                _cancel(cancel_event)
                raise SemanticUnavailable('inference_failed', '本地向量推理失败或超时，未返回伪造结果。') from None
            finally:
                finished.set(); watcher.join(timeout=1)
            _cancel(cancel_event)
            if timed_out.is_set(): raise SemanticUnavailable('inference_timeout','本地向量推理超时。')
            if output.ndim != 3 or output.shape[0] != len(texts) or output.shape[2] != self.dimension:
                raise SemanticUnavailable('vector_dimension','模型返回向量形状无效。')
            mask = feed['attention_mask'].astype(np.float32)[..., None]
            mean = (output*mask).sum(axis=1)/np.maximum(mask.sum(axis=1), 1e-9)
            return [_vector(row.tolist(), self.dimension) for row in mean]
        finally: self.lock.release()


def _backend(directory, cancel_event=None):
    _cancel(cancel_event)
    directory = Path(directory).resolve()
    try:
        signature = tuple((name, (directory/name).stat().st_size, (directory/name).stat().st_mtime_ns)
                          for name in (*ASSETS, 'manifest.json'))
    except OSError:
        raise SemanticUnavailable('model_missing', '尚未安装本地向量模型；请运行 src/memory/setup_semantic_memory.py。') from None
    key = (str(directory), signature, ALGORITHM)
    while not _CACHE_LOCK.acquire(timeout=0.05): _cancel(cancel_event)
    try:
        if key in _CACHE: return _CACHE[key]
        try:
            if (directory/'manifest.json').stat().st_size > 65536: raise ValueError()
            manifest = json.loads((directory/'manifest.json').read_text(encoding='utf-8'))
            if (not isinstance(manifest,dict) or manifest.get('model') != MODEL_ID
                    or manifest.get('revision') != REVISION or manifest.get('dimension') != 384):
                raise ValueError()
            for name, (size, sha) in ASSETS.items():
                _cancel(cancel_event)
                path = directory/name
                if path.stat().st_size != size: raise ValueError()
                digest = hashlib.sha256()
                with path.open('rb') as stream:
                    while chunk := stream.read(1024*1024):
                        _cancel(cancel_event); digest.update(chunk)
                if digest.hexdigest() != sha: raise ValueError()
        except (OSError, ValueError, TypeError):
            raise SemanticUnavailable('model_integrity', '本地向量模型文件或校验不匹配；未使用模型。') from None
        fingerprint = hashlib.sha256(json.dumps([MODEL_ID, REVISION, ASSETS, ALGORITHM], sort_keys=True).encode()).hexdigest()
        instance = LocalEmbedder(directory, fingerprint)
        # Drop obsolete asset generations from this directory. In-flight calls
        # retain their own reference; no caller gets a partially replaced session.
        for old in list(_CACHE):
            if old[0] == str(directory): del _CACHE[old]
        _CACHE[key] = instance
        return instance
    finally: _CACHE_LOCK.release()


class SemanticMemory:
    def __init__(self, store, model_dir=None, embedder=None):
        self.store = store
        self.model_dir = Path(model_dir) if model_dir is not None else store.data_dir/'models'/MODEL_FOLDER
        self._injected = embedder  # Synthetic tests only; production uses fixed verified assets.
        with store._connection() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS semantic_documents(
                    id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, source_stamp TEXT NOT NULL,
                    content_hash TEXT NOT NULL, dimension INTEGER NOT NULL, chunk_count INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS semantic_vectors(
                    document_id TEXT NOT NULL, part INTEGER NOT NULL, offset INTEGER NOT NULL,
                    end_offset INTEGER NOT NULL, vector BLOB NOT NULL,
                    PRIMARY KEY(document_id,part));
                CREATE INDEX IF NOT EXISTS semantic_fingerprint ON semantic_documents(fingerprint);
            ''')
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='recall_documents'").fetchone():
                lifecycle.ensure_schema(db)

    @staticmethod
    def _eligible(db):
        from long_memory import human_chat_clause, human_message_clause
        return ('d.archived=0 AND '+lifecycle.active_sql()+' AND '+lifecycle.source_sql(db)+
            " AND (d.kind='note' OR EXISTS(SELECT 1 FROM chats c WHERE c.id=d.chat_id AND c.archived=0"+human_chat_clause(db)+"))"+
            " AND (d.kind='note' OR EXISTS(SELECT 1 FROM messages m WHERE m.id=d.message_id AND m.status='complete'"+human_message_clause(db)+"))")

    def _embedder(self, cancel_event=None):
        _cancel(cancel_event)
        engine = self._injected or _backend(self.model_dir, cancel_event)
        if (type(engine.dimension) is not int or not 1<=engine.dimension<=4096
                or not isinstance(engine.fingerprint,str) or not engine.fingerprint or len(engine.fingerprint)>256):
            raise SemanticUnavailable('model_metadata','本地向量模型元数据无效。')
        return engine

    @staticmethod
    def _unavailable(error, **extra):
        return {'available':False,'code':error.code,'reason':str(error),'items':[],**extra}

    def status(self):
        try: engine = self._embedder()
        except SemanticUnavailable as error: return self._unavailable(error)
        with self.store._connection() as db:
            count = db.execute('SELECT count(*) FROM semantic_documents WHERE fingerprint=?', (engine.fingerprint,)).fetchone()[0]
        return {'available':True,'model':engine.model,'fingerprint':engine.fingerprint,'dimension':engine.dimension,
                'indexed_documents':count,'local_only':True}

    def _remove_inactive(self):
        with self.store._connection() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='recall_documents'").fetchone(): return 0
            removed = db.execute('DELETE FROM semantic_documents WHERE id NOT IN (SELECT d.id FROM recall_documents d WHERE '+self._eligible(db)+')').rowcount
            db.execute('DELETE FROM semantic_vectors WHERE document_id NOT IN (SELECT id FROM semantic_documents)')
        return removed

    def sync(self, cancel_event=None, max_documents=200):
        _bounded_int(max_documents, 1, 10000, '单次索引条目数')
        indexed, removed, pending = 0, 0, 0
        try:
            _cancel(cancel_event)
            removed = self._remove_inactive()
            engine = self._embedder(cancel_event)
            with self.store._connection() as db:
                if not db.execute("SELECT 1 FROM sqlite_master WHERE name='recall_documents'").fetchone():
                    return {'available':True,'indexed':0,'removed':removed,'pending':0,'cancelled':False}
                rows = db.execute('''SELECT d.id,d.title,d.content,d.updated_at,m.fingerprint,m.source_stamp,m.content_hash,m.chunk_count
                    FROM recall_documents d LEFT JOIN semantic_documents m ON m.id=d.id WHERE '''+self._eligible(db)+'''
                    ORDER BY (m.id IS NULL) DESC,d.updated_at DESC''').fetchall()
            for row in rows:
                _cancel(cancel_event)
                title, content = _plain(row['title'], row['content'])
                checksum = _digest(title, content)
                if row['fingerprint'] == engine.fingerprint and row['content_hash'] == checksum:
                    if row['source_stamp'] != row['updated_at']:
                        with self.store._connection() as db:
                            db.execute('UPDATE semantic_documents SET source_stamp=? WHERE id=? AND fingerprint=? AND content_hash=?',
                                       (row['updated_at'],row['id'],engine.fingerprint,checksum))
                    continue
                if indexed >= max_documents:
                    pending += 1; continue
                chunks = engine.chunks(content, cancel_event=cancel_event)
                if not isinstance(chunks,list) or len(chunks)>20000:
                    raise SemanticUnavailable('chunk_invalid','本地向量分片数据无效。')
                prepared = []
                for part, chunk in enumerate(chunks):
                    if (not isinstance(chunk,dict) or type(chunk.get('offset')) is not int or type(chunk.get('end')) is not int
                            or not 0<=chunk['offset']<chunk['end']<=len(content)
                            or chunk.get('text')!=content[chunk['offset']:chunk['end']]):
                        raise SemanticUnavailable('chunk_invalid','本地向量分片偏移无效。')
                    prepared.append(chunk)
                vectors = []
                for start in range(0, len(prepared), 16):
                    _cancel(cancel_event)
                    batch = prepared[start:start+16]
                    encoded = engine.embed([chunk['text'] for chunk in batch], cancel_event=cancel_event)
                    if not isinstance(encoded,list) or len(encoded)!=len(batch):
                        raise SemanticUnavailable('vector_count','模型返回向量数量无效。')
                    vectors.extend(_vector(value, engine.dimension) for value in encoded)
                _cancel(cancel_event)
                with self.store._connection() as db:
                    db.execute('BEGIN IMMEDIATE')
                    current = db.execute('SELECT d.title,d.content,d.updated_at,d.archived FROM recall_documents d WHERE d.id=? AND '+self._eligible(db),(row['id'],)).fetchone()
                    if current is None or current['archived'] or _digest(*_plain(current['title'],current['content']))!=checksum:
                        pending += 1; continue
                    db.execute('DELETE FROM semantic_vectors WHERE document_id=?',(row['id'],))
                    db.execute('''INSERT INTO semantic_documents VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                        fingerprint=excluded.fingerprint,source_stamp=excluded.source_stamp,content_hash=excluded.content_hash,
                        dimension=excluded.dimension,chunk_count=excluded.chunk_count''',
                        (row['id'],engine.fingerprint,current['updated_at'],checksum,engine.dimension,len(vectors)))
                    db.executemany('INSERT INTO semantic_vectors VALUES(?,?,?,?,?)',
                        [(row['id'],part,chunk['offset'],chunk['end'],struct.pack('<'+str(engine.dimension)+'f',*vector))
                         for part,(chunk,vector) in enumerate(zip(prepared,vectors))])
                indexed += 1
            return {'available':True,'indexed':indexed,'removed':removed,'pending':pending,'cancelled':False,
                    'fingerprint':engine.fingerprint,'local_only':True}
        except SemanticCancelled:
            return {'available':True,'indexed':indexed,'removed':removed,'pending':pending,'cancelled':True}
        except SemanticUnavailable as error:
            return self._unavailable(error,indexed=indexed,removed=removed,pending=pending,cancelled=False)

    def search(self, project_id, provider, model, query, limit=20, exclude_chat_id='', kind='all', cancel_event=None):
        from store import _selection
        _selection(provider,model)
        _bounded_int(limit,1,50,'语义检索数量')
        if not isinstance(query,str) or not query.strip() or len(query)>5000 or '\x00' in query or kind not in ('all','note','archive'):
            raise ValueError('语义检索参数无效。')
        if not isinstance(exclude_chat_id,str) or len(exclude_chat_id)>80:
            raise ValueError('排除对话参数无效。')
        with self.store._connection() as db:
            self.store._project(db,project_id)
            if exclude_chat_id and self.store._chat(db,exclude_chat_id)['project_id']!=project_id:
                raise ValueError('排除对话不属于此项目。')
            eligible=self._eligible(db)
        try:
            engine = self._embedder(cancel_event)
            where = eligible+" AND (d.scope='global' OR (d.project_id=? AND (d.scope='project' OR (d.scope='model' AND d.provider=? AND d.model=?))))"
            args = [project_id,provider,model,engine.fingerprint]
            where += ' AND m.fingerprint=? AND d.updated_at=m.source_stamp'
            if kind!='all': where+=' AND d.kind=?'; args.append(kind)
            if exclude_chat_id: where+=" AND (d.kind='note' OR d.chat_id!=?)"; args.append(exclude_chat_id)
            documents = {}
            with self.store._connection() as db:
                lifecycle.register_source_checks(db)
                if not db.execute("SELECT 1 FROM sqlite_master WHERE name='recall_documents'").fetchone():
                    source_rows = []
                else:
                    source_rows = db.execute('''SELECT d.id,d.title,d.content,m.content_hash,m.dimension,m.chunk_count
                        FROM recall_documents d JOIN semantic_documents m ON m.id=d.id WHERE '''+where,args)
                for row in source_rows:
                    _cancel(cancel_event)
                    title,content = _plain(row['title'],row['content'])
                    if _digest(title,content) == row['content_hash']:
                        documents[row['id']] = {'length':len(content),'dimension':row['dimension'],'chunks':row['chunk_count']}
            if not documents:
                return {'available':True,'items':[],'fingerprint':engine.fingerprint,'local_only':True}
            _cancel(cancel_event)
            safe_query = _plain('',query)[1]
            query_parts = engine.chunks(safe_query, cancel_event=cancel_event)
            # Queries use the entire bounded question through max-score matching,
            # rather than silently discarding every word after token 128.
            query_vectors = []
            for start in range(0,len(query_parts),16):
                batch = query_parts[start:start+16]
                result = engine.embed([chunk['text'] for chunk in batch],cancel_event=cancel_event)
                if not isinstance(result,list) or len(result)!=len(batch):
                    raise SemanticUnavailable('vector_count','查询模型返回向量数量无效。')
                query_vectors.extend(_vector(value,engine.dimension) for value in result)
            if not query_vectors:
                raise SemanticUnavailable('query_empty','本地分词器未能生成有效查询向量。')
            best, corrupt = {}, 0
            with self.store._connection() as db:
                lifecycle.register_source_checks(db)
                # Iterate blobs without duplicating long document text for every
                # chunk or loading the entire vector database into RAM.
                rows = db.execute('''SELECT d.id,v.offset,v.end_offset,v.vector FROM recall_documents d
                    JOIN semantic_documents m ON m.id=d.id JOIN semantic_vectors v ON v.document_id=d.id
                    WHERE '''+where,args)
                for row in rows:
                    _cancel(cancel_event)
                    identity = row['id']
                    metadata = documents.get(identity)
                    if metadata is None: continue
                    raw = row['vector']
                    if (metadata['dimension']!=engine.dimension or not isinstance(raw,bytes) or len(raw)!=engine.dimension*4
                            or not 0<=row['offset']<row['end_offset']<=metadata['length']):
                        corrupt += 1; continue
                    try:
                        vector = _vector(list(struct.unpack('<'+str(engine.dimension)+'f',raw)),engine.dimension)
                    except SemanticUnavailable:
                        corrupt += 1; continue
                    score = max((sum(a*b for a,b in zip(vector,q)) for q in query_vectors), default=-1.0)
                    if identity not in best or score > best[identity]['score']:
                        best[identity] = {'id':identity,'score':min(1.0,max(-1.0,score)),
                                          'offset':row['offset'],'end_offset':row['end_offset']}
            items = sorted(best.values(),key=lambda row:(-row['score'],row['id']))[:limit]
            return {'available':True,'items':items,'fingerprint':engine.fingerprint,'local_only':True,
                    'corrupt_vectors_skipped':corrupt}
        except SemanticCancelled:
            return {'available':True,'items':[],'cancelled':True}
        except SemanticUnavailable as error:
            return self._unavailable(error)
