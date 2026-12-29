"""Saved mixed desktop traffic, served from a disposable Workbench."""
import json
import sys
from test_team_runtime_integration import TeamRuntimeIntegrationTests


def seed(f):
    from PIL import Image, ImageDraw
    store, cid = f.app.store, f.chat['id']
    image = Image.new('RGB', (600, 380), '#f0f4f7')
    draw = ImageDraw.Draw(image)
    for i, h in enumerate([85, 103, 165, 238, 229, 280]):
        x = 39 + 90 * i
        draw.rounded_rectangle((x, 335-h, x+64, 335), 7, fill='#398479' if i == 5 else '#8fbeb7')
    image.save(f.workspace / '月度趋势.png')
    store.add_message(cid, 'user', '检查月度报告里的图和文字是否一致。')
    mid = store.add_message(cid, 'assistant', '', 'team_a', 'fixture-model', 'pending')['id']
    store.save_process_segment(mid, 1, 1, '已读完报告和数据表，接下来核对增长最快的月份。')
    store.save_process_segment(mid, 2, 2, '', kind='thought', elapsed_ms=4400)
    store.save_process_segment(mid, 3, 3, '四月的增量最大，六月的总量最高。图注需要区分这两个指标。')
    def receipt(name, anchor, **args):
        return dict(name=name, status='complete', arguments=args, after_segment=anchor)
    store.save_tools(mid, [receipt('read_file', 0, path='月报.md'), receipt('read_file', 0, path='明细.csv'),
                           dict(receipt('codex_subAgentActivity', 1, activity='started', agent='/root/数据复核'),
                                call_id='one', target_agent_id='review'),
                           receipt('view_image', 2, path='月度趋势.png'),
                           dict(receipt('codex_subAgentActivity', 2, activity='completed', agent='/root/数据复核'),
                                call_id='done', target_agent_id='review'),
                           receipt('edit_file', 3, path='月报.md')])
    aux = store.auxiliary_project(f.project['id'], '复核')
    child_id = store.create_chat(aux['id'], 'team_b', 'fixture-model', '图表校对',
                                 auxiliary_parent=(cid, mid))['id']
    store.add_message(child_id, 'user', '先看初稿。')
    store.add_message(child_id, 'assistant', '初稿还缺两个月。', 'team_b', '图表助手',
                      auxiliary_parent=(cid, mid))
    store.add_message(child_id, 'user', '后续轮次的无关任务。')
    store.add_message(child_id, 'assistant', '后续轮次的无关回复。')
    store.add_message(child_id, 'user', '逐月核实增量和总量。')
    child = store.add_message(child_id, 'assistant', '', 'team_b', '图表助手', 'pending',
                              auxiliary_parent=(cid, mid))['id']
    store.save_process_segment(child, 1, 1, '已逐项比对六个月的数据，图中的柱高与表格一致。')
    store.save_tools(child, [receipt('read_file', 0, path='明细.csv')])
    store.update_message(child, content='建议将“增长最快”改为“总量最高”。', status='complete')
    store.add_message(child_id, 'assistant', '后续轮次不应出现在这里。')
    store.update_message(mid, content='已改好图注，保留了原图。', status='complete')
    return child_id


if __name__ == '__main__':
    fixture = TeamRuntimeIntegrationTests()
    fixture.setUp()
    try:
        child = seed(fixture)
        print(json.dumps(dict(port=fixture.httpd.server_port, token=fixture.app.token,
                              chat_id=fixture.chat['id'], child=child)), flush=True)
        sys.stdin.readline()
    finally:
        fixture.tearDown()
