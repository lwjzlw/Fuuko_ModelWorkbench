"""Offline Bilibili protocol and boundary tests; no personal account or network."""
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import urllib.error
import urllib.parse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths
import plugin_bilibili as b
from native_tools import ToolError

BV = 'BV1xx411c7mD'
INFO = {'aid': 2, 'bvid': BV, 'title': 'fixture', 'pages': [
    {'page':1,'cid':10,'part':'one','duration':100}, {'page':2,'cid':20,'part':'two','duration':200}]}
TRACK = {'lan':'ai-zh','lan_doc':'自动字幕','ai_type':1,'subtitle_url':'https://aisubtitle.hdslb.com/fixture.json?token=synthetic'}


class BilibiliTests(unittest.TestCase):
    def setUp(self):
        self.native = SimpleNamespace(data=Path('not-used'))
        self.enterContext(patch('bilibili_auth.get_cookie', return_value=''))
        self.enterContext(patch('bilibili_auth.public_status', return_value={'configured':False,'status':'未登录'}))
        self.enterContext(patch.object(b,'_COOLDOWN',0))
        self.enterContext(patch.object(b,'_NEXT_REQUEST',0))
        self.enterContext(patch.object(b,'_WBI',('',0)))

    def test_wbi_fixed_external_vector_and_escaping(self):
        key = 'ea1db124af3c7062474693fa704f4ff8'
        self.assertEqual(b._sign({'foo':'bar','baz':1},key,1700000000),
                         'baz=1&foo=bar&wts=1700000000&w_rid=0c5f11a238916d4556aeff87fbbca276')
        q = b._sign({'foo':"中文 空格!'()*"},key,1700000000)
        self.assertIn('foo=%E4%B8%AD%E6%96%87%20%E7%A9%BA%E6%A0%BC&',q)
        nav = {'code':-101,'data':{'wbi_img':{
            'img_url':'https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png',
            'sub_url':'https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png'}}}
        with patch.object(b,'_request_json',return_value=nav) as req:
            self.assertEqual(b._wbi_key(''),key)
            self.assertEqual(b._wbi_key(''),key)
            self.assertEqual(req.call_count,1)

    def test_video_identifiers_and_url_restrictions(self):
        self.assertEqual(b._video_ref(BV),({'bvid':BV},1))
        self.assertEqual(b._video_ref('av2'),({'aid':2},1))
        self.assertEqual(b._video_ref('https://www.bilibili.com/video/'+BV+'/?p=2&tracking=anything'),({'bvid':BV},2))
        for value in ('https://evil.test/video/'+BV, 'https://www.bilibili.com.evil.test/video/'+BV,
                      'https://secret@'+'www.bilibili.com/video/'+BV, 'https://www.bilibili.com:8443/video/'+BV,
                      'https://www.bilibili.com/video/'+BV+'?p=-1', 'BVbad', 'av0',
                      'https://www.bilibili.com/bangumi/play/ep1'):
            with self.subTest(value=value), self.assertRaises(ToolError): b._video_ref(value)

    def test_cdn_never_receives_cookie_and_api_does(self):
        class Response(io.BytesIO):
            pass
        calls = []
        def open_request(req, **kwargs):
            calls.append(req)
            return Response(b'{"body":[]}')
        with patch.object(b,'_throttle'), patch.object(b,'_opener',return_value=SimpleNamespace(open=open_request)):
            b._request_json(TRACK['subtitle_url'],'SESSDATA=synthetic',subtitle=True)
            b._request_json(b.API+'/x/web-interface/nav','SESSDATA=synthetic')
        self.assertIsNone(calls[0].get_header('Cookie'))
        self.assertEqual(calls[1].get_header('Cookie'),'SESSDATA=synthetic')
        for url in ('https://localhost/a','http://aisubtitle.hdslb.com/a','https://aisubtitle.hdslb.com.evil.test/a',
                    'https://u:p@'+'aisubtitle.hdslb.com/a','https://aisubtitle.hdslb.com:9443/a'):
            with self.subTest(url=url), self.assertRaises(ToolError): b._safe_url(url,subtitle=True)

    def test_redirects_and_errors_never_leak_signed_urls(self):
        url = TRACK['subtitle_url']
        error = urllib.error.HTTPError(url,302,'secret-error',{'Location':'https://evil.test'},None)
        with patch.object(b,'_throttle'), patch.object(b,'_opener',return_value=SimpleNamespace(open=lambda *a,**k: (_ for _ in ()).throw(error))):
            with self.assertRaises(ToolError) as caught: b._request_json(url,subtitle=True)
        self.assertNotIn('synthetic',str(caught.exception))
        self.assertEqual(caught.exception.code,'bilibili_http')
        self.assertIsNone(b._NoRedirect().redirect_request(None,None,302,'',{},'https://evil.test'))

    def test_risk_response_and_http_risk_cooldown(self):
        with self.assertRaises(ToolError) as caught: b._api_error(-352)
        self.assertEqual(caught.exception.code,'bilibili_rate_limited')
        with self.assertRaises(ToolError): b._throttle()
        error = urllib.error.HTTPError(b.API,412,'private',{},None)
        with patch.object(b,'_throttle'), patch.object(b,'_opener',return_value=SimpleNamespace(open=lambda *a,**k: (_ for _ in ()).throw(error))):
            with self.assertRaises(ToolError) as caught: b._request_json(b.API+'/x/test')
        self.assertEqual(caught.exception.code,'bilibili_rate_limited')

    def test_status_distinguishes_anonymous_login_and_risk(self):
        for code, login in ((-101,False),(0,True)):
            with patch.object(b,'_request_json',return_value={'code':code,'data':{'isLogin':login}}):
                self.assertEqual(b.call(self.native,'bilibili_status',{})['logged_in'],login)
        with patch.object(b,'_request_json',return_value={'code':-352}):
            with self.assertRaises(ToolError): b.call(self.native,'bilibili_status',{})
        with patch.object(b,'_request_json',return_value={'code':0,'data':{'isLogin':'false'}}):
            with self.assertRaises(ToolError): b.call(self.native,'bilibili_status',{})

    def subtitles(self, args=None, *, player=None, body=None):
        player = player if player is not None else {'login_mid':1,'subtitle':{'subtitles':[TRACK]}}
        body = body if body is not None else [{'from':0,'to':2,'content':'first'},{'from':10,'to':12,'content':'second'}]
        with patch.object(b,'_video',return_value=(INFO,2)), patch.object(b,'_api',return_value=player) as req, \
             patch.object(b,'_request_json',return_value={'body':body}) as cdn:
            result = b.call(self.native,'bilibili_subtitles',dict({'video':BV},**(args or {})))
        return result, req, cdn

    def test_part_cid_and_subtitle_continuation(self):
        first, req, cdn = self.subtitles({'limit':1})
        self.assertEqual(req.call_args.args[1]['cid'],20)
        self.assertEqual(first['part'],2)
        self.assertTrue(first['is_ai'])
        self.assertEqual(first['next_offset'],1)
        self.assertTrue(first['segments'][0]['timestamp_url'].endswith('?p=2&t=0'))
        last,_,_ = self.subtitles({'limit':1,'offset':1})
        self.assertEqual(last['segments'][0]['text'],'second')
        self.assertIsNone(last['next_offset'])
        self.assertNotIn('synthetic', json.dumps(first))

    def test_subtitle_statuses_are_not_invented_content(self):
        fixtures = [({'login_mid':1,'need_login_subtitle':True},'login_required'),
                    ({'login_mid':0},'login_required_or_unavailable'), ({'login_mid':1},'no_subtitles')]
        for player, status in fixtures:
            result,_,cdn = self.subtitles(player=player)
            self.assertEqual(result['status'],status)
            self.assertEqual(result['segments'],[])
            cdn.assert_not_called()
        result,_,cdn = self.subtitles({'language':'en'})
        self.assertEqual(result['status'],'language_unavailable')
        cdn.assert_not_called()

    def test_subtitle_bad_timing_and_wrong_part_are_rejected(self):
        for body in ([{'from':0,'to':206,'content':'wrong video'}], [{'from':float('nan'),'to':2,'content':'bad'}]):
            with self.assertRaises(ToolError): self.subtitles(body=body)
        with self.assertRaises(ToolError): self.subtitles({'part':3})

    def test_long_caption_tail_and_keyword_are_preserved(self):
        body = [{'from':0,'to':10,'content':'x'*3000+'needle'}]
        result,_,_ = self.subtitles({'keyword':'needle'},body=body)
        self.assertEqual(len(result['segments'][0]['text']),3006)
        raw = '数学条件 x<y 且 z>0 &lt;保留原文'
        result,_,_ = self.subtitles(body=[{'from':0,'to':1,'content':raw}])
        self.assertEqual(result['segments'][0]['text'],raw)
        with self.assertRaises(ToolError): self.subtitles(body=[{'from':0,'to':10,'content':'x'*20001}])

    def test_subtitle_output_budget_has_no_skipped_segments(self):
        body = [{'from':i,'to':i+1,'content':str(i)+'x'*2000} for i in range(30)]
        offset, seen = 0, []
        while offset is not None:
            result,_,_ = self.subtitles({'offset':offset,'limit':100},body=body)
            self.assertLess(len(json.dumps(result,ensure_ascii=False)),60000)
            seen.extend(r['start'] for r in result['segments'])
            offset = result['next_offset']
        self.assertEqual(seen,list(range(30)))

    def test_long_part_list_has_bounded_continuation(self):
        info = dict(INFO,pages=[{'page':i,'cid':i,'part':'长'*300,'duration':10} for i in range(1,501)])
        first = b._metadata(info,{'part_limit':100})
        self.assertEqual(first['next_part_offset'],100)
        self.assertLess(len(json.dumps(first,ensure_ascii=False)),60000)
        last = b._metadata(info,{'part_offset':400,'part_limit':100})
        self.assertEqual(last['parts'][0]['part'],401)
        self.assertIsNone(last['next_part_offset'])

    def test_comment_cursor_and_within_page_continuation(self):
        data = {'cursor':{'next':99,'is_end':False,'all_count':4},
                'replies':[{'rpid':i,'content':{'message':'text'}} for i in range(3)]}
        with patch.object(b,'_video',return_value=(INFO,1)), patch.object(b,'_api',return_value=data) as api:
            first = b.call(self.native,'bilibili_comments',{'video':BV,'limit':2})
            self.assertEqual(first['next_arguments']['cursor'],0)
            self.assertEqual(first['next_arguments']['offset'],2)
            last = b.call(self.native,'bilibili_comments',first['next_arguments'])
            self.assertEqual([r['id'] for r in last['comments']],['2'])
            self.assertEqual(last['next_arguments']['cursor'],99)
            self.assertEqual(api.call_args.args[1]['next'],0)
        data['cursor']['is_end'] = True
        with patch.object(b,'_video',return_value=(INFO,1)), patch.object(b,'_api',return_value=data):
            self.assertIsNone(b.call(self.native,'bilibili_comments',{'video':BV,'offset':2})['next_arguments'])

    def test_search_bootstraps_buvid_and_does_not_send_arbitrary_urls(self):
        def response(path, params, cookie, **kwargs):
            if path.endswith('/spi'): return {'b_3':'public-device-id'}
            self.assertEqual(path,'/x/web-interface/wbi/search/type')
            self.assertEqual(cookie,'buvid3=public-device-id')
            return {'result':[{'bvid':BV,'title':'<em>match</em>','author':'UP'}], 'numResults':2,'numPages':2}
        with patch.object(b,'_api',side_effect=response):
            result = b.call(self.native,'bilibili_search',{'query':'match','limit':1})
        self.assertEqual(result['results'][0]['title'],'match')
        self.assertEqual(result['next_page'],2)
        self.assertNotIn('public-device-id',json.dumps(result))
        with patch.object(b,'_api',side_effect=[{'b_3':'public-device-id'}, {'result':[{},{}],'numPages':5}]):
            with self.assertRaises(ToolError) as caught:
                b.call(self.native,'bilibili_search',{'query':'match','limit':1})
            self.assertEqual(caught.exception.code,'bilibili_pagination')

    def test_user_metadata_and_upload_pagination(self):
        with patch.object(b,'_api',return_value={'name':'creator','sign':'intro','level':6}) as api:
            info=b.call(self.native,'bilibili_user_info',{'mid':2})
            self.assertEqual(api.call_args.args[:2],('/x/space/wbi/acc/info',{'mid':2}))
            self.assertEqual(info['source_url'],'https://space.bilibili.com/2')
        data={'list':{'vlist':[{'bvid':BV,'title':'upload','author':'creator','mid':2,'play':42}]},'page':{'count':3}}
        with patch.object(b,'_api',return_value=data) as api:
            first=b.call(self.native,'bilibili_user_videos',{'mid':2,'limit':1})
            self.assertEqual(first['videos'][0]['stats']['view'],42)
            self.assertEqual(first['next_page'],2)
            last=b.call(self.native,'bilibili_user_videos',{'mid':2,'limit':1,'page':3})
            self.assertIsNone(last['next_page'])
            self.assertEqual(api.call_args.args[1]['pn'],3)


if __name__ == '__main__':
    unittest.main()
