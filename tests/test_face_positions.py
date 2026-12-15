from ui.panels import flip, tree


def group(front, back, name='group'):
    return {'name': name, 'front': front, 'back': back, 'flipped': False}


def test_pairs_and_group_order():
    gs = [group(['picker'],['lab.visualizer']), group(['history'],['sliders.hsl']),
          group(['sliders.hsv','sliders.oklab','sliders.oklch'],['sliders.rgb','sliders.vhsv','sliders.lab'])]
    ids = ('sliders.rgb','sliders.hsv','sliders.vhsv','sliders.hsl','mixer','sliders.oklab',
           'sliders.lab','sliders.oklch','history')
    column = tree.Split(tree.VERTICAL,tuple(map(tree.Leaf, ids)),(),False,8)
    layout = flip.arrange(column, gs)
    assert layout == flip.arrange(layout, gs)
    assert set(layout.panels()) == set(ids)
    for side in flip.SIDES:
        wanted = [p for g in gs for p in g[side] if p in ids]
        assert [p for p in layout.panels() if p in wanted] == wanted
    assert flip.move_group(gs, 2, 0) == [gs[0], gs[2], gs[1]]
    assert flip.move_group(gs, 0, 3) == gs
    assert flip.assign(gs, 2, 'front', 'sliders.hsv', 3)[2]['front'] == ['sliders.oklab','sliders.oklch','sliders.hsv']
    assert flip.assign(gs, 2, 'front', 'sliders.oklab', 2) == gs
    assert flip.assign(gs, 2, 'back', 'history', 1)[2]['back'][1] == 'history'
    assert flip.assign(gs, 0, 'front', 'history', 0)[0]['front'] == ['picker', 'history']
    assert gs[1]['front'] == ['history']


def test_preserves_dock_shape_and_exclusions():
    gs = [group(['mixer','sliders.hsv'],['sliders.rgb','history'])]
    tabs = tree.Tabs((),1,(('sliders.rgb','mixer'),('sliders.hsv','history')))
    node = tree.Split(tree.HORIZONTAL, (tabs, tree.Leaf('wheel.rgb')), (.3,.7))
    assert flip.arrange(node,gs).children[1] == node.children[1]
    assert flip.arrange(node,gs).sizes == node.sizes
    assert flip.arrange(node,gs).children[0].current == 1
    assert flip.valid_groups([group(['wheel.hsv'],['lab.visualizer'])],floating=True)
    assert flip.valid_groups([group(['wheel.hsv'], ['lab.visualizer'])])
    assert not flip.valid_groups([group(['wheel.hsv'], ['picker'])])


def test_ungrouped_panel_between_pairs_keeps_its_drop_slot():
    gs = [group(['sliders.hsv'], ['sliders.rgb']), group(['history'], ['mixer'])]
    ids = ('sliders.hsv', 'sliders.rgb', 'swatch_bar', 'history', 'mixer')
    node = tree.Split(tree.VERTICAL, tuple(map(tree.Leaf, ids)))
    assert flip.arrange(node, gs) == node
    moved = flip.arrange(node, gs[::-1])
    assert moved.panels() == ('history', 'mixer', 'swatch_bar', 'sliders.hsv', 'sliders.rgb')
    assert flip.arrange(moved, gs[::-1]) == moved


def test_ungrouped_vhsv_cannot_split_the_third_group_on_either_face():
    gs = [group(['picker'], ['lab.visualizer']), group(['history'], ['mixer']),
          group(['sliders.hsv', 'sliders.oklab', 'sliders.oklch'], ['sliders.rgb', 'sliders.lab'])]
    ids = ('history', 'mixer', 'sliders.rgb', 'sliders.hsv', 'sliders.vhsv',
           'sliders.lab', 'sliders.oklab', 'sliders.oklch')
    node = tree.Split(tree.VERTICAL, tuple(map(tree.Leaf, ids)))
    layout = flip.arrange(node, gs)
    assert layout.panels() == ('history', 'mixer', 'sliders.hsv', 'sliders.rgb',
                               'sliders.oklab', 'sliders.lab', 'sliders.oklch', 'sliders.vhsv')
    for flipped, side in ((False, 'front'), (True, 'back')):
        gs[2]['flipped'] = flipped
        hidden = flip.hidden({flip.KEY: gs})
        assert [p for p in layout.panels() if p not in hidden] == ['history', *gs[2][side], 'sliders.vhsv']
        assert flip.arrange(layout, gs) == layout


def test_dragged_back_rows_move_together_across_a_group_gap():
    gs = [group(['picker'], ['lab.visualizer']), group(['history'], ['mixer']),
          group(['sliders.rgb'], ['sliders.hsv', 'sliders.oklab'])]
    gs[2]['flipped'] = True
    page = ('sliders.oklab', 'sliders.vhsv', 'sliders.rgb', 'sliders.hsv',
            'swatch_bar', 'history', 'mixer')
    dragged = flip.follow_order(gs, page)
    assert dragged[0] == gs[0]
    assert dragged[1]['back'] == ['sliders.oklab', 'sliders.hsv']
    tabs = tree.Tabs((), 1, (('sliders.lab',), page))
    layout = flip.arrange(tabs, dragged)
    assert layout.pages[1] == ('sliders.rgb', 'sliders.oklab', 'sliders.hsv', 'sliders.vhsv',
                               'swatch_bar', 'history', 'mixer')
    moved = flip.move_group(dragged, 2, 0)
    assert flip.arrange(layout, moved).pages[1] == ('history', 'mixer', 'sliders.vhsv', 'swatch_bar',
                                                   'sliders.rgb', 'sliders.oklab', 'sliders.hsv')
