PROFILE = {'title': '平洲换乘站·行李转盘补扫',
 'direction': '扫描时间与入库时间双水位检索',
 'summary': '抵达大厅的转盘扫码器会离线缓存。工作人员向领取柜台提供最后可信转盘，需复核补传事件时间并拦截同刻矛盾。',
 'object': '开放领取的行李批次、转盘扫码事件及迟报更正凭证',
 'outcome': '带实际扫描时刻、入库延迟和冲突处理状态的领取转盘指引',
 'workflow': ['核对批次的开放领取时间。',
              '按扫码时刻与入库时刻读取可见事件。',
              '超过新鲜期转人工核查。',
              '按设备日志补传脱机场景的扫描。',
              '柜台按新发布版本更正领取指引。']}

RECORDS = [{'id': 'BAG-87', 'kind': 'arrival', 'at_claim': True, 'claim_start': 140},
 {'id': 'SCAN-1',
  'kind': 'scan',
  'bag': 'BAG-87',
  'reader': 'READER-3',
  'position': 'BELT-4',
  'time': 149,
  'arrived': 150,
  'revision': 1},
 {'id': 'SCAN-2',
  'kind': 'scan',
  'bag': 'BAG-87',
  'reader': 'READER-3',
  'position': 'BELT-8',
  'time': 185,
  'arrived': 201,
  'revision': 1},
 {'id': 'SCAN-3',
  'kind': 'scan',
  'bag': 'BAG-87',
  'reader': 'READER-3',
  'position': 'BELT-8',
  'time': 156,
  'arrived': 155,
  'revision': 1}]

POLICY = {'max_age': 45, 'active_belts': ['BELT-4', 'BELT-8']}

OTHER_POLICY = {'max_age': 47, 'active_belts': ['BELT-4', 'BELT-8']}

DEMOS = [({'bag': 'BAG-87', 'now': 190}, 'BELT-4'),
 ({'bag': 'BAG-87', 'now': 139}, None),
 ({'bag': 'BAG-87', 'now': 201}, 'BELT-8')]

COMMANDS = {'backfill_reader_scan': '回补脱机设备扫描。', 'invalidate_reader_scan': '撤回核验错误的扫读。'}


WALKTHROUGH = {'dirty_status': 200, 'dirty_items': 0, 'expected_top': 'BELT-8'}
