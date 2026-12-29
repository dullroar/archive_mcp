"""Optional MCP-32/33 live proof. Synthetic PNG, tiny ONNX graph and offline page."""
import os
import sys
import tempfile
from pathlib import Path

import onnx
from onnx import TensorProto, helper
from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import sync_playwright

import catalog
from intake import digest, identity
from private_review import Encoder, ocr


def proof(root, engine, language, font):
    page = root / 'renamed.png'
    image = Image.new('RGB', (1024, 256), 'white')
    draw = ImageDraw.Draw(image)
    draw.text((30, 60), 'INVOICE TOTAL PAYMENT PRIVATE SAMPLE', font=ImageFont.truetype(str(font), 36),
              fill='black')
    image.save(page)
    row = dict(id='keep', source_sha256=identity('master'), sha256=digest(page), output=page.name)
    model = root / 'fixture.onnx'
    graph = helper.make_graph([helper.make_node('ReduceMean', ['image'], ['vector'], axes=[2, 3], keepdims=0)],
                              'fixture', [helper.make_tensor_value_info('image', TensorProto.FLOAT, [1, 3, 224, 224])],
                              [helper.make_tensor_value_info('vector', TensorProto.FLOAT, [1, 3])])
    onnx.save(helper.make_model(graph, opset_imports=[helper.make_opsetid('', 13)], ir_version=9), model)
    encoder = Encoder(model, dict(model_sha256=digest(model), preprocessing='clip-rgb-center-224-v1',
                                  width=3, model_revision='test-v1'))
    result = encoder.encode(root, row)
    assert result['provider'] == 'CPUExecutionProvider' and len(result['values']) == 3
    evidence = ocr(root, row, binary=engine, binary_sha256=digest(engine),
                   traineddata=language, data_sha256=digest(language))
    assert 'financial_terms' in evidence['cues'] and 'private' not in str(evidence).lower()
    assert digest(page) == row['sha256']
    print('ONNX CPU graph and local Tesseract evidence passed')
    targets = {'a': dict(path=page.name, sha256=row['sha256']), 'b': dict(path='gone.png', sha256=identity('gone'))}
    rows = [dict(id=f'{k}-{n}', primary_id=k, sha256=targets[k]['sha256'], path='before.png')
            for k in targets for n in range(2)]
    data = catalog.publish(root, rows, targets, ['a'])
    assert len(data['history']) == 4
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'))
        tab = browser.new_page(offline=True)
        tab.goto((root / 'catalog.html').as_uri())
        tab.fill('#query', 'gone')
        assert tab.locator('li:visible').count() == 0
        tab.fill('#query', 'RENAMED')
        assert tab.locator('li:visible').count() == 2
        assert 'gone' not in tab.content() and 'before' not in tab.content()
        browser.close()
    print('Offline browser search passed with duplicate retained and excluded occurrences')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as work:
        proof(Path(work).resolve(), *(Path(p).resolve() for p in sys.argv[1:]))
