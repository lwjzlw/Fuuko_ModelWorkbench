"""Synthetic Git repositories and mocked public services. Never real credentials."""
from __future__ import annotations
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from email.message import Message
from types import SimpleNamespace
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import plugin_git as git
import plugin_web as web
from native_tools import ToolError


class FakeNative:
    mode='read'
    def __init__(self,root): self.root=Path(root)
    def path(self,path):
        resolved=(self.root/path).resolve()
        if not resolved.is_relative_to(self.root): raise ToolError('scope','synthetic outside path')
        if resolved.name=='.env': raise ToolError('credential_path','synthetic protected path')
        return resolved


@unittest.skipUnless(shutil.which('git'),'Git unavailable')
class GitTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='work-plugin-git-',dir=ROOT/'work')
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name); self.native=FakeNative(self.root)
        self.run_git('init','-q')
        (self.root/'file.txt').write_text('before\n',encoding='utf-8')
        self.run_git('add','file.txt'); self.run_git('-c','user.name=Synthetic','-c','user.email=synthetic@example.invalid','commit','-qm','Synthetic initial commit')
    def run_git(self,*args):
        result=subprocess.run([shutil.which('git'),*args],cwd=self.root,env=git._environment(),stdin=subprocess.DEVNULL,capture_output=True,timeout=20,creationflags=git.NO_WINDOW)
        self.assertEqual(result.returncode,0,result.stderr)
        return result.stdout
    def test_status_log_diff_read_only_and_scoped(self):
        (self.root/'file.txt').write_text('after\n',encoding='utf-8')
        before=(self.root/'.git/index').read_bytes()
        result=git.call(self.native,'git_status',{})
        self.assertIn('file.txt',result['text']);self.assertTrue(result['read_only'])
        self.assertIn('Synthetic initial commit',git.call(self.native,'git_log',{'limit':1})['text'])
        self.assertIn('+after',git.call(self.native,'git_diff',{})['text'])
        self.assertEqual(git.call(self.native,'git_diff',{'staged':True})['text'],'')
        self.assertEqual((self.root/'.git/index').read_bytes(),before)
        with self.assertRaises(ToolError):git.call(self.native,'git_status',{'path':'..'})
    def test_filters_pager_external_diff_fsmonitor_cannot_run(self):
        marker=self.root/'SHOULD_NOT_EXIST'
        command='echo unsafe > "'+str(marker).replace('\\','/')+'"'
        for name in ('core.fsmonitor','core.pager','diff.external','diff.unsafe.textconv','filter.unsafe.clean','filter.unsafe.process'):
            self.run_git('config',name,command)
        self.run_git('config','filter.unsafe.required','true')
        (self.root/'.gitattributes').write_text('*.txt filter=unsafe diff=unsafe\n',encoding='utf-8')
        (self.root/'file.txt').write_text('changed\n',encoding='utf-8')
        self.assertIn('file.txt',git.call(self.native,'git_status',{})['text'])
        self.assertIn('+changed',git.call(self.native,'git_diff',{})['text'])
        self.assertFalse(marker.exists())
    def test_invalid_mode_arguments_and_environment(self):
        self.native.mode='chat'
        with self.assertRaises(ToolError):git.call(self.native,'git_status',{})
        self.native.mode='read'
        for name,args in [('git_log',{'limit':101}),('git_log',{'limit':True}),('git_diff',{'staged':'yes'}),('git_status',{'extra':'bad'}),('git_delete',{})]:
            with self.assertRaises(ToolError):git.call(self.native,name,args)
        with patch.dict(os.environ,{'OPENAI_API_KEY':'SYNTHETIC','GIT_CONFIG_COUNT':'1','GIT_CONFIG_KEY_0':'core.fsmonitor','GIT_DIR':'outside','AWS_ACCESS_KEY_ID':'SYNTHETIC'}):
            env=git._environment()
        for name in ('OPENAI_API_KEY','GIT_CONFIG_COUNT','GIT_CONFIG_KEY_0','GIT_DIR','AWS_ACCESS_KEY_ID'):self.assertNotIn(name,env)
        self.assertEqual(env['GIT_CONFIG_GLOBAL'],os.devnull)
    def test_bounded_output_and_safe_git_errors(self):
        (self.root/'file.txt').write_text('x'*90000,encoding='utf-8')
        result=git.call(self.native,'git_diff',{})
        self.assertTrue(result['truncated']);self.assertLessEqual(len(result['text']),git.MAX_OUTPUT)
        with self.assertRaises(ToolError) as caught:git._run([shutil.which('git'),'SYNTHETIC_PRIVATE_ERROR'],self.root)
        self.assertNotIn('SYNTHETIC_PRIVATE_ERROR',caught.exception.message)
    def test_diff_cannot_read_protected_tracked_files(self):
        (self.root/'.env').write_text('old fixture',encoding='utf-8')
        self.run_git('add','.env')
        result=git.call(self.native,'git_diff',{'staged':True})
        self.assertEqual(result['text'],'');self.assertEqual(result['protected_files_omitted'],1)
        (self.root/'file.txt').write_text('public change',encoding='utf-8')
        (self.root/'.env').write_text('SYNTHETIC_PROTECTED_VALUE',encoding='utf-8')
        result=git.call(self.native,'git_diff',{})
        self.assertIn('public change',result['text']);self.assertNotIn('SYNTHETIC_PROTECTED_VALUE',result['text'])


class Response:
    def __init__(self,raw,kind='text/html',**headers):
        self.stream=io.BytesIO(raw);self.headers=Message()
        self.headers['Content-Type']=kind
        for key,value in headers.items():self.headers[key]=value
    def read1(self,size):return self.stream.read(size)
    def __enter__(self):return self
    def __exit__(self,*args):pass


class WebTests(unittest.TestCase):
    def test_private_targets_credentials_and_redirect_are_rejected(self):
        for url in ('http://example.org','https://127.0.0.1','https://[::1]/','https://10.0.0.1','https://169.254.169.254/latest/meta-data/','https://100.100.100.200','https://user:pass@example.org','https://localhost','https://service.internal','https://example.org:8443','https://example.org?api_key=abc','https://198.18.0.1'):
            with self.subTest(url=url),self.assertRaises(ToolError):web._target(url)
        with self.assertRaises(ToolError) as caught:web._NoRedirect().redirect_request(None,None,302,'',{},'https://127.0.0.1')
        self.assertEqual(caught.exception.code,'redirect_refused')
    def test_dns_public_and_fakeip_allowed_private_or_mixed_denied(self):
        def address(ip):return [(socket.AF_INET,socket.SOCK_STREAM,6,'',(ip,443))]
        for ip in ('93.184.216.34','198.18.0.4'):
            with patch.object(web.socket,'getaddrinfo',return_value=address(ip)):
                self.assertEqual(web._addresses('public.example',time.monotonic()+1)[0][-1][0],ip)
        for addresses in (address('127.0.0.1'),address('93.184.216.34')+address('192.168.0.1')):
            with patch.object(web.socket,'getaddrinfo',return_value=addresses),self.assertRaises(ToolError):web._addresses('public.example',time.monotonic()+1)
    def test_fetch_has_no_authorization_and_is_bounded(self):
        opener=SimpleNamespace(open=lambda *args,**kwargs:Response(b'<p>ok</p>'))
        with patch.object(web,'_addresses',return_value=[]),patch.object(web,'_opener',return_value=opener):
            self.assertEqual(web._fetch('https://example.org',accept='text/html')[0],b'<p>ok</p>')
        captured=[]
        def open_(request,**kwargs):captured.append(request);return Response(b'ok',kind='text/plain')
        with patch.object(web,'_addresses',return_value=[]),patch.object(web,'_opener',return_value=SimpleNamespace(open=open_)):
            web._fetch('https://example.org',accept='text/plain')
        self.assertNotIn('Authorization',captured[0].headers);self.assertNotIn('Cookie',captured[0].headers)
        for response in (Response(b'12345'),Response(b'x',**{'Content-Length':'5'}),Response(b'x',**{'Content-Encoding':'gzip'})):
            with patch.object(web,'MAX_BYTES',4),patch.object(web,'_addresses',return_value=[]),patch.object(web,'_opener',return_value=SimpleNamespace(open=lambda *a,**kw:response)),self.assertRaises(ToolError):web._fetch('https://example.org',accept='text/plain')
    def test_html_extracts_body_links_not_script_or_navigation(self):
        html=b'<title>Example</title><nav>navigation</nav><main><h1>Body</h1><p>Useful <b>text</b>.</p><script>SECRET_SCRIPT</script><a href="/paper">Paper</a><a href="http://localhost/private">bad</a></main><footer>footer</footer>'
        with patch.object(web,'_fetch',return_value=(html,'text/html','utf-8','https://example.org/')):
            result=web.web_read('https://example.org')
        self.assertEqual(result['title'],'Example');self.assertIn('Useful text.',result['text'])
        for word in ('SECRET_SCRIPT','navigation','footer'):self.assertNotIn(word,result['text'])
        self.assertEqual(result['links'],[{'url':'https://example.org/paper','text':'Paper'}])
    def test_truncation_unknown_charset_and_nontext_response(self):
        with patch.object(web,'_fetch',return_value=(b'x'*1500,'text/plain','unknown-charset','https://example.org')):
            result=web.web_read('https://example.org',1000)
        self.assertTrue(result['truncated']);self.assertEqual(len(result['text']),1000)
        with patch.object(web,'_fetch',return_value=(b'PDF','application/pdf','utf-8','https://example.org')),self.assertRaises(ToolError):web.web_read('https://example.org')
    def test_search_lookup_metadata_and_abstract_not_fulltext(self):
        item={'DOI':'10.1234/test','title':['Synthetic title'],'author':[{'given':'A','family':'Researcher'}],
              'published':{'date-parts':[[2024,1,2]]},'abstract':'<jats:p>Synthetic <b>abstract</b></jats:p>'}
        with patch.object(web,'_crossref',return_value={'items':[item]}) as fetch:
            result=web.papers_search('synthetic physics',1)
        self.assertIn('query.bibliographic=synthetic+physics',fetch.call_args.args[0]);self.assertEqual(result['papers'][0]['abstract'],'Synthetic abstract')
        self.assertFalse(result['papers'][0]['full_text_retrieved'])
        with patch.object(web,'_crossref',return_value=item) as fetch:result=web.paper_lookup('https://doi.org/10.1234/test')
        self.assertEqual(fetch.call_args.args[0],'https://api.crossref.org/works/10.1234%2Ftest');self.assertEqual(result['paper']['published'],[2024,1,2])
        self.assertEqual(web._paper({'DOI':'10.1234/no-abstract'})['abstract'],'')
    def test_metadata_bad_arguments_and_fixed_domain(self):
        for name,args in [('papers_search',{'query':'x','limit':11}),('papers_search',{'query':'x','limit':True}),('papers_search',{'query':''}),('paper_lookup',{'doi':'https://example.org/notdoi'}),('papers_search',{'query':'x','local_file':'secret'}),('run_script',{})]:
            with self.assertRaises(ToolError):web.call(None,name,args)
        with self.assertRaises(ToolError):web._target('https://other.example/works',fixed_host='api.crossref.org')
        with patch.object(web,'_fetch',return_value=(b'{}','application/json','utf-8','https://api.crossref.org')),self.assertRaises(ToolError):web._crossref('https://api.crossref.org/works')


if __name__=='__main__':unittest.main(verbosity=2)
