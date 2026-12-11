import json
from pathlib import Path
import subprocess
import urllib.error
import urllib.request

import pytest
from PIL import Image

from cham.web_ui import MOBILE_HTML
from cham.web_mvp import WebMvpController
from test_phase2b_web import _start_server, _stop_server


def run_visibility(state,ready=True,image_complete=True,image_width=96,rendered=None):
    start='// BEGIN RECALL MASCOT'
    code=MOBILE_HTML.split(start,1)[1].split('// END RECALL MASCOT',1)[0] if start in MOBILE_HTML else ''
    script='''const banner={hidden:true};const image={complete:IMAGE_COMPLETE,naturalWidth:IMAGE_WIDTH};
    const list={querySelector:()=>RENDERED ? {} : null};
    const document={getElementById:id=>({recallMascot:banner,recallMascotImage:image,nowList:list})[id]};
    let lastState=STATE;let recallStateReady=READY;
    '''.replace('IMAGE_COMPLETE',json.dumps(image_complete)).replace('IMAGE_WIDTH',str(image_width)).replace('STATE',json.dumps(state)).replace('READY',json.dumps(ready)).replace('RENDERED',json.dumps(bool(state['now_items']) if rendered is None else rendered))
    result=subprocess.run(['node','-e',script+code+'\nupdateRecallMascot();console.log(JSON.stringify(!banner.hidden));'],
                          capture_output=True,encoding='utf-8')
    assert result.returncode==0,result.stderr
    return json.loads(result.stdout)


def test_mascot_markup_is_single_decorative_fixed_size_and_initially_hidden():
    assert MOBILE_HTML.count('id="recallMascot"')==1
    assert 'id="recallMascot" hidden' in MOBILE_HTML
    assert 'id="recallMascotImage"' in MOBILE_HTML
    assert 'alt="" width="40" height="40"' in MOBILE_HTML
    assert '아, 참! 챙길 일이 있어요.' in MOBILE_HTML
    assert '.recall-mascot[hidden]' in MOBILE_HTML


def test_fixed_local_asset_and_unknown_asset_are_not_file_server(tmp_path):
    server,thread,base=_start_server(tmp_path/'synthetic.sqlite3')
    try:
        with urllib.request.urlopen(base+'/assets/cham-sparrow-96.png') as response:
            assert response.headers.get_content_type()=='image/png'
            data=response.read()
        expected=Path(__import__('cham.web_ui',fromlist=['x']).__file__).parent/'assets/cham-sparrow-96.png'
        assert data==expected.read_bytes()
        with Image.open(expected) as img:
            assert img.size==(96,96) and img.mode=='RGBA'
            assert img.getextrema()[3][0]==0
        for path in ('/assets/unknown.png','/assets/../web_mvp.py'):
            with pytest.raises(urllib.error.HTTPError) as error: urllib.request.urlopen(base+path)
            assert error.value.code==404
    finally: _stop_server(server,thread)


def test_actual_memory_match_cancel_reconnect_complete_controls_single_mascot(tmp_path):
    c=WebMvpController(tmp_path/'synthetic.sqlite3')
    states=[c.get_home_state()]
    p=c.propose({'utterance':'민지 만나면 우산 돌려줄래'})['proposals'][0]
    c.confirm_memory({'proposal':p,'approved':True,'request_id':'mascot-memory'})
    states.append(c.get_home_state())
    c.add_sample_meeting({'person':'민수','request_id':'unmatched'})
    assert run_visibility(c.get_home_state()) is False
    c.add_sample_meeting({'person':'민지','request_id':'meeting-a'})
    states.append(c.get_home_state())
    a=next(x for x in states[-1]['active_meetings'] if x['people']==['민지'])
    c.cancel_sample_meeting({'context_id':a['context_id'],'expected_revision':a['context_revision'],'request_id':'cancel-a'})
    states.append(c.get_home_state())
    c.add_sample_meeting({'person':'민지','request_id':'meeting-b'})
    states.append(c.get_home_state())
    item=states[-1]['now_items'][0]
    c.complete_memory({'memory_id':item['memory_id'],'expected_revision':item['memory_revision'],'request_id':'complete'})
    states.append(c.get_home_state())
    assert [run_visibility(s) for s in states]==[False,False,True,False,True,False]


@pytest.mark.parametrize('ready,complete,width,rendered,expected',[
    (False,True,96,True,False),(True,False,96,True,False),(True,True,0,True,False),
    (True,True,96,False,False),(True,True,96,True,True),
],ids=['loading_or_error','image_loading','image_error','not_rendered','matched'])
def test_mascot_waits_for_valid_state_image_and_rendered_memory(ready,complete,width,rendered,expected):
    assert run_visibility({'now_items':[{'memory_id':'synthetic'}]},ready,complete,width,rendered) is expected
