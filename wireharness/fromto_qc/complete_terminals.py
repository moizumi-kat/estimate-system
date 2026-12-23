# -*- coding: utf-8 -*-
"""
前工程「図面完成化」= 製造前に、端子名が“別TEXT”で描かれているだけでデータ欄が空の機器
(例 インバータ 東芝VF-S15: 端子名をTERMINAL属性でなく図面上のTEXTで表示し、端子位置を示す
TB属性も持たない)について、TEXT→端子マーカー(SYM円)の1対1マッチングで端子名を読み取り、
図面の“入れるべき属性”(位置=TB / 名前=TERMINAL<n>)に書き込んで「完成版DXF」を出力する。

設計原則(茂泉様方針):
  * 完成版は製造に必要な情報を全て備えた「永久保存版マスタ」(メンテでも使う正本)。
  * 非破壊: 元図面は保存し、不足を補った完成版を別途出力。
  * ◎誤答ゼロ: 確信できる(近接一意)対応のみ書き込み、曖昧/無TEXTは書かず「不備」として
    差戻す(推測は永久記録に残るので絶対に書かない)。
  * 既存の端子データ(TB/TERMINAL が記入済み)や TEMPLATE 点を持つ機器は一切変更しない=回帰ゼロ。

書き込み後は、変更していない geometry.DrawingModel._terminals が TB+TERMINAL から端子を生成
する(トレーサ本体は不変)。
"""
import re
import os
import json
import math
import shutil
import ezdxf

_NUM = re.compile(r'^-?\d+(\.\d+)?$')
MATCH_TOL = 70.0     # SYM円とTEXTの対応を認める最大距離(ブロックローカル座標・mm)
CIRC_RMAX = 40       # 端子マーカーとみなすSYM円の最大半径
TEXT_MAXLEN = 6      # 端子名とみなすTEXTの最大文字数(機器名/型式/番号の長い文字列を除外)

# ── 2人目: 機器型式ベースの端子補完(印字もSYM/TEXTも無いリレー族の規約端子) ───────────
# 由来: 制御リレー(RU4S/RU2S/MY等・ブロック LA_AXR＋接点 _LS_A--T/_LS_B--T)は端子名が図面の
# どこにも無い(ブロック定義に SYM円もTEXTも無く・属性も空)。端子番号は機器型式の標準規約で
# 2人目が付ける『不可測分』(LEARNING_NOTES 0bc-143)。ここを型式から安全に補完する。
# ◎誤答ゼロ方針:
#   * コイルは族共通で必ず 13/14(実測 148/148 が TERMINAL1=14/TERMINAL2=13 で完全一致)=確信→書く。
#   * 接点は極割付(どの接点が何極=5/6/7か)も上下の向き(COM↔NO=9↔5)も図面に符号化されず、
#     実測でも単極でさえ 9/5 と 5/9 の両並びが在る→推測は◎誤答リスク→書かずに不備(確認ゲート)。
_REL_COIL_BLK = 'LA_AXR'
_REL_A_BLK = '_LS_A--T'      # a接点(NO側)
_REL_B_BLK = '_LS_B--T'      # b接点(NC側)
_REL_PATTERNS = {'relay_RU4S', 'relay_RU2S', 'relay_R87F'}   # COM9-12/NO5-8/NC1-4/coil13-14 統一規約の族
_LIB_CACHE = None


def _rel_lib():
    global _LIB_CACHE
    if _LIB_CACHE is None:
        with open(os.path.join(os.path.dirname(__file__), 'terminal_library.json'), encoding='utf-8') as f:
            _LIB_CACHE = json.load(f)
    return _LIB_CACHE


def _relay_pattern(a):
    """コイルブロック属性 a(TYPE/PARTS)→リレー族パターン名。リレー族(統一規約)のみ返す。
    PARTS=='AXR'(補助リレー)は型式に依らずリレー。接触器(A1/A2)は PARTS=MS/MC=非該当=不変。"""
    lib = _rel_lib()
    ty = (a.get('TYPE', '') or '').upper()
    parts = (a.get('PARTS', '') or '')
    for m in lib.get('match', []):
        pat = m.get('pattern')
        if pat not in _REL_PATTERNS:
            continue
        if 'type_contains' in m and m['type_contains'].upper() in ty:
            return pat
        if m.get('parts') and m['parts'] == parts:
            return pat
    return None


def _rel_has_term(a):
    return any(re.fullmatch(r'TERMINAL\d+', k) and a[k] for k in a)


def _rel_set(ins, tag, val):
    for x in ins.attribs:
        if x.dxf.tag == tag:
            x.dxf.text = val
            return
    ins.add_attrib(tag=tag, text=val, insert=(ins.dxf.insert.x, ins.dxf.insert.y))


def complete_relays(doc):
    """2人目: リレー族の規約端子を型式から補完(確信=コイルのみ書く／接点は不備=確認ゲート)。
    戻り: {'written':[{sym,terminal}...], 'defects':[{sym,pos,cand}...]}。回帰ゼロ(既記入・非リレーは不変)。"""
    msp = doc.modelspace()
    groups = {}   # (dev,dev1) -> {'coil':(ins,a), 'contacts':[(ins,a,'A'/'B')], 'pattern':name}
    for ins in msp.query('INSERT'):
        a = {x.dxf.tag: (x.dxf.text or '').strip() for x in (ins.attribs or [])}
        dev = a.get('DEVICE', '')
        if not dev:
            continue
        key = (dev, a.get('DEVICE1', ''))
        g = groups.setdefault(key, {'coil': None, 'contacts': [], 'pattern': None})
        if ins.dxf.name == _REL_COIL_BLK:
            p = _relay_pattern(a)
            if p:
                g['coil'] = (ins, a)
                g['pattern'] = p
        elif ins.dxf.name == _REL_A_BLK:
            g['contacts'].append((ins, a, 'A'))
        elif ins.dxf.name == _REL_B_BLK:
            g['contacts'].append((ins, a, 'B'))
    written = []
    defects = []
    for (dev, d1), g in groups.items():
        if not g['pattern']:
            continue   # 既知のリレー族コイルが無い＝対象外(非リレー/接触器/未知)＝不変
        sym = dev + ('-' + d1 if d1 else '')
        pat = _rel_lib()['patterns'][g['pattern']]
        # コイル: 必ず 13/14(実測で TERMINAL1=14/TERMINAL2=13 に完全一致)。空のみ書く。
        if g['coil']:
            cins, ca = g['coil']
            if not _rel_has_term(ca):
                coil = pat['coil']           # ['13','14']
                _rel_set(cins, 'TERMINAL1', coil[1])   # 14
                _rel_set(cins, 'TERMINAL2', coil[0])   # 13
                written.append({'sym': sym, 'terminal': '%s/%s' % (coil[1], coil[0])})
        # 接点: 極割付・上下向きが図面に無い→書かず不備(確認ゲートで人が確定)。空のみ対象。
        for ins, a, kind in g['contacts']:
            if _rel_has_term(a):
                continue
            cand = pat['com'] + (pat['no'] if kind == 'A' else pat['nc'])
            defects.append({'sym': sym, 'pos': (round(ins.dxf.insert.x), round(ins.dxf.insert.y)),
                            'cand': cand, 'kind': kind})
    return {'written': written, 'defects': defects}


def _block_terminal_points(blk):
    """ブロック定義内の TEMPLATE レイヤ POINT 数(既存の端子表現)。"""
    return sum(1 for be in blk if be.dxftype() == 'POINT' and be.dxf.layer == 'TEMPLATE')


def _extract_sym_text(blk):
    """ブロック定義から SYM円(端子位置, ローカル) と 端子名候補TEXT(ローカル) を取り出す。"""
    circs = []
    texts = []
    for be in blk:
        t = be.dxftype()
        if t == 'CIRCLE' and be.dxf.layer == 'SYM' and be.dxf.radius < CIRC_RMAX:
            circs.append((round(be.dxf.center.x, 1), round(be.dxf.center.y, 1)))
        elif t == 'TEXT':
            s = (be.dxf.text or '').strip()
            if s and len(s) <= TEXT_MAXLEN:
                texts.append((round(be.dxf.insert.x, 1), round(be.dxf.insert.y, 1), s))
    return circs, texts


def _match(circs, texts, tol=MATCH_TOL):
    """SYM円↔TEXT の1対1貪欲マッチング(距離昇順・各円/各TEXTは一度だけ・tol内のみ)。
    戻り: {円index: 名前}。tol内にTEXTが無い円は含めない(=不備)。"""
    pairs = sorted((math.hypot(cx - tx, cy - ty), ci, ti)
                   for ci, (cx, cy) in enumerate(circs)
                   for ti, (tx, ty, _s) in enumerate(texts))
    cname = {}
    used_t = set()
    for dist, ci, ti in pairs:
        if ci in cname or ti in used_t:
            continue
        if dist > tol:
            break
        cname[ci] = texts[ti][2]
        used_t.add(ti)
    return cname


def plan_insert(ins, doc):
    """1つのINSERTについて完成化の計画を返す。書き込む機器でなければ None。
    戻り: {'sym','device','pos','write':[(terminal_name, dx, dy)], 'defects':[(dx,dy)]}
    write=確信して書き込む端子 / defects=端子マーカーだがTEXT対応が取れない(=要人手)。"""
    if not ins.attribs:
        return None
    a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
    dev = a.get('DEVICE', '')
    if not dev:
        return None
    # 既に端子データ(TERMINAL記入済み or TB有り)を持つ機器は対象外=不変
    has_term = any(a.get(k) for k in a if re.fullmatch(r'TERMINAL\d+', k))
    has_tb = bool(a.get('TB', '').strip())
    if has_term or has_tb:
        return None
    blk = doc.blocks.get(ins.dxf.name)
    if blk is None:
        return None
    # TEMPLATE点を持つ機器は既存経路で端子が取れるので対象外=不変
    if _block_terminal_points(blk) > 0:
        return None
    circs, texts = _extract_sym_text(blk)
    if not circs:
        return None
    cname = _match(circs, texts)
    if not cname:
        return None
    sym = dev + ('-' + a['DEVICE1'] if a.get('DEVICE1') else '')
    write = [(cname[ci], circs[ci][0], circs[ci][1]) for ci in sorted(cname)]
    defects = [circs[ci] for ci in range(len(circs)) if ci not in cname]
    return {'sym': sym, 'device': dev, 'pos': (round(ins.dxf.insert.x), round(ins.dxf.insert.y)),
            'write': write, 'defects': defects, 'ins': ins}


def _apply(plan):
    """計画どおり INSERT に TB属性 と TERMINAL<n>属性 を書き込む(確信分のみ)。"""
    ins = plan['ins']
    names = [w[0] for w in plan['write']]
    tb = ','.join('%g,%g' % (w[1], w[2]) for w in plan['write'])
    # 既存TERMINAL属性に順に値を入れ、足りなければ追加
    term_attrs = {x.dxf.tag: x for x in ins.attribs if re.fullmatch(r'TERMINAL\d+', x.dxf.tag)}
    for i, nm in enumerate(names, 1):
        tag = 'TERMINAL%d' % i
        if tag in term_attrs:
            term_attrs[tag].dxf.text = nm
        else:
            ins.add_attrib(tag=tag, text=nm, insert=(ins.dxf.insert.x, ins.dxf.insert.y))
    # TB属性(無ければ追加)
    tb_attr = next((x for x in ins.attribs if x.dxf.tag == 'TB'), None)
    if tb_attr is not None:
        tb_attr.dxf.text = tb
    else:
        ins.add_attrib(tag='TB', text=tb, insert=(ins.dxf.insert.x, ins.dxf.insert.y))


def complete_dxf(in_path, out_path):
    """in_path のDXFを完成化して out_path に保存。戻り: {'written':[...], 'defects':[...]}。
    written=書き込んだ(機器,端子)一覧 / defects=TEXT対応が取れず人手が要る端子一覧。"""
    doc = ezdxf.readfile(in_path)
    msp = doc.modelspace()
    written = []
    defects = []
    for ins in list(msp.query('INSERT')):
        plan = plan_insert(ins, doc)
        if not plan:
            continue
        _apply(plan)
        for nm, dx, dy in plan['write']:
            written.append({'sym': plan['sym'], 'terminal': nm})
        for dx, dy in plan['defects']:
            defects.append({'sym': plan['sym'], 'pos': plan['pos'], 'local': (dx, dy)})
    # 2人目: リレー族の規約端子(型式ベース)を補完(コイルを書き・接点は不備=確認ゲート)。
    rel = complete_relays(doc)
    for w in rel['written']:
        written.append({'sym': w['sym'], 'terminal': w['terminal']})
    for d in rel['defects']:
        defects.append({'sym': d['sym'], 'pos': d['pos'], 'cand': d.get('cand'), 'kind': d.get('kind')})
    doc.saveas(out_path)
    return {'written': written, 'defects': defects}


_TRACE_COMPLETE = True   # トレース前に完成化(リレーコイル等の型式端子補完)を適用。A/B用トグル(既定ON)。
# 押しボタン(PBS等)の端子補完。空欄TERMINALに登録接点ピン(contact_inventory)を書く。環境変数
# PUSH_COMPLETE=0 で無効(A/B用)。既定ON(茂泉様確定2026-12: HW1B-M120B等の押しボタン登録を効かせる)。
_PUSH_COMPLETE = (os.environ.get('PUSH_COMPLETE', '1') != '0')
_PUSH_PARTS = {'PBS', 'PB'}     # 押しボタン(操作器)
# 押ボタンの a/b接点を DEVICE2(ON/OFF) で設計確定ピンへ割付(ON=13/14=入・OFF=11/12=切)。
# 在庫がNC未登録でも切(OFF)を生成できる。PBS_DEV2=0 で従来(在庫ペア順)に戻す(A/B用)。既定ON。
_PBS_DEV2 = (os.environ.get('PBS_DEV2', '1') != '0')
# 接触器(MC)の接点ブロック端子補完。型式データシートで接点番号が確定する接触器(例 三菱S-T10=
# コイルA1-A2+11-12(NC)+23-24/33-34/43-44(NO)。terminal_cache登録 is_contactor+contact_pairs)に
# 限り、_LS_A--T(NO)/_LS_B--T(NC)の空欄端子を補完する。NO接点は機能互換(同機器の別NO=OK/ハーネス
# ルール)なので位置順割付で連結回復。リレー(AXR)は従来どおり不変(確認ゲート)=回帰ゼロ。
# 環境変数 CONTACTOR_COMPLETE=0 で無効(A/B用)。既定ON(茂泉様確定2026-12: 型式登録で接点を埋める)。
_CONTACTOR_COMPLETE = (os.environ.get('CONTACTOR_COMPLETE', '1') != '0')


def complete_pushbuttons(doc, inv=None):
    """2人目: 押しボタン(PBS)の空欄端子を、登録済み接点ピン(contact_inventory)で補完する。
    各押しボタン(DEVICE,DEVICE1)の複数接点インスタンスに、登録NO→NCの順でピン対を割付ける
    (TERMINAL1=上=対[0] / TERMINAL2=下=対[1])。既記入は不変(回帰ゼロ)。登録の無い機器は不変。
    接点の上下向き(どちらが入出力)は図面に符号化されないが、連結(どの機器と繋がるか)は端子番号に
    依らず回復する=build_sheetが結線できる(◎誤答ゼロ: 番号は登録値=推測でなく登録・連結は確信)。"""
    from . import contact_inventory as _ci
    import collections as _collections
    inv = inv if inv is not None else _ci.load()
    msp = doc.modelspace()
    groups = _collections.defaultdict(list)
    for ins in msp.query('INSERT'):
        a = {x.dxf.tag: (x.dxf.text or '').strip() for x in (ins.attribs or [])}
        if a.get('PARTS', '') not in _PUSH_PARTS:
            continue
        dev = a.get('DEVICE', '')
        if not dev:
            continue
        groups[(dev, a.get('DEVICE1', ''))].append(ins)
    written = []
    for (dev, d1), insts in groups.items():
        pairs = _ci.pairs_for(dev, 'NO', inv=inv) + _ci.pairs_for(dev, 'NC', inv=inv)
        if not pairs:
            continue
        sym = dev + ('-' + d1 if d1 else '')
        # 上(y大)→下 で安定順、同yはx昇順。各インスタンス=1接点に1ペア。
        insts.sort(key=lambda i: (-round(float(i.dxf.insert.y)), round(float(i.dxf.insert.x))))
        pi = 0
        for ins in insts:
            t1 = next((x for x in ins.attribs if x.dxf.tag == 'TERMINAL1'), None)
            t2 = next((x for x in ins.attribs if x.dxf.tag == 'TERMINAL2'), None)
            if t1 is None or t2 is None:
                continue
            if t1.dxf.text.strip() or t2.dxf.text.strip():
                continue                      # 既記入=不変(回帰ゼロ)
            # 【2026-12-22 茂泉様: 押ボタンa/b接点解決】DEVICE2(ON/OFF)で設計確定の入/切ピンを割付。
            # ON=a接点(NO)=13/14=入 / OFF=b接点(NC)=11/12=切(_onoff_switchの規約と一致・図面102で実在確認)。
            # 在庫(手本学習)が'3'のNCを欠くため全接点が入になる問題を、設計ラベルから◎で解消。
            # DEVICE2が無い/不明の押ボタンは従来の在庫ペア割付にフォールバック(回帰ゼロ)。
            _a2 = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            _d2 = _a2.get('DEVICE2', '').strip().upper()
            if _PBS_DEV2 and _d2 in ('ON', '入'):
                p = ('13', '14')
            elif _PBS_DEV2 and _d2 in ('OFF', '切'):
                p = ('11', '12')
            elif pi < len(pairs):
                p = pairs[pi]
                pi += 1
            else:
                continue
            t1.dxf.text = p[0]
            t2.dxf.text = p[1]
            written.append({'sym': sym, 'terminal': '%s/%s' % (p[0], p[1])})
    return {'written': written}


def _collect_dev_types(paths):
    """全シート横断で (DEVICE, DEVICE1) -> (PARTS, TYPE) を収集。接触器のコイル(型式付き)は接点とは
    別シート(例 D001 の SI_S-T10)に在るため、接点ブロックの型式解決に横断マップが要る。
    採点/produce は seq(F/H/L)+skel(E) のみを完成化に渡す(D001は含まれない)ので、与えられた各DXFの
    『同一ディレクトリの全DXF』(内部配置図 D001 等)も型式ソースとして走査する(読取のみ=非破壊)。"""
    import glob as _glob
    srcs = []
    seen = set()
    for p in (paths or []):
        if not p or not re.search(r'\.(dxf|DXF)$', p):
            continue
        d = os.path.dirname(os.path.abspath(p))
        for q in sorted(_glob.glob(os.path.join(d, '*.DXF')) + _glob.glob(os.path.join(d, '*.dxf'))):
            rp = os.path.realpath(q)
            if rp not in seen:
                seen.add(rp)
                srcs.append(q)
    m = {}
    for p in srcs:
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in (ins.attribs or [])}
            dev = a.get('DEVICE', '')
            typ = a.get('TYPE', '')
            parts = a.get('PARTS', '')
            if dev and (typ or parts):
                m.setdefault((dev, a.get('DEVICE1', '')), (parts, typ))
    return m


def complete_contact_blocks(doc, dev_type_map):
    """接触器(MC)の接点ブロック(_LS_A--T=NO / _LS_B--T=NC)の空欄端子を、型式登録の
    contact_pairs(terminal_cache: is_contactor かつ datasheet裏取り確定)で補完する。
    dev_type_map=(DEVICE,DEVICE1)->(PARTS,TYPE)(全シート横断)。NO接点は機能互換(同機器の別NO接点
    =OK/ハーネスルール)なので位置順割付で連結回復。NC/NOは_LSブロック種別で確定=推測でない。
    リレー(接触器でない=is_contactor無し)は不変=確認ゲート維持=回帰ゼロ。既記入は不変。"""
    from . import terminal_fetch as _tf
    import collections as _collections
    cache = _tf.load_cache()             # 型式固有の接点スキーム(terminal_cache)を直接引く
    msp = doc.modelspace()               # (terminal_db は汎用MCを先に返すため cache を優先する)
    groups = _collections.defaultdict(lambda: {'NO': [], 'NC': []})
    for ins in msp.query('INSERT'):
        nm = ins.dxf.name
        if nm == _REL_A_BLK:
            kind = 'NO'
        elif nm == _REL_B_BLK:
            kind = 'NC'
        else:
            continue
        a = {x.dxf.tag: (x.dxf.text or '').strip() for x in (ins.attribs or [])}
        dev = a.get('DEVICE', '')
        if not dev:
            continue
        groups[(dev, a.get('DEVICE1', ''))][kind].append(ins)
    written = []
    for (dev, d1), g in groups.items():
        pt = dev_type_map.get((dev, d1)) or dev_type_map.get((dev, ''))
        if not pt:
            continue
        parts, typ = pt
        # 型式固有のスキームは terminal_cache を直接引く(resolve は汎用MCを先に返すため不可)。
        # 完全一致→前方一致(型式サフィックス違いを吸収)。
        t = (typ or '').strip().upper()
        defn = cache.get(t)
        if defn is None:
            for key, ent in cache.items():
                if t and (t.startswith(key) or key.startswith(t)):
                    defn = ent
                    break
        # 接触器(datasheetスキーム確定)のみ対象。リレー/未登録は不変(確認ゲート)。
        if not defn or not defn.get('is_contactor') or not defn.get('contact_pairs'):
            continue
        cp = defn['contact_pairs']
        sym = dev + ('-' + d1 if d1 else '')
        for kind in ('NC', 'NO'):
            pairs = cp.get(kind, [])
            blks = sorted(g[kind], key=lambda i: (-round(float(i.dxf.insert.y)),
                                                  round(float(i.dxf.insert.x))))
            pi = 0
            for ins in blks:
                if pi >= len(pairs):
                    break
                t1 = next((x for x in ins.attribs if x.dxf.tag == 'TERMINAL1'), None)
                t2 = next((x for x in ins.attribs if x.dxf.tag == 'TERMINAL2'), None)
                if t1 is None or t2 is None:
                    continue
                if t1.dxf.text.strip() or t2.dxf.text.strip():
                    continue                  # 既記入=不変(回帰ゼロ)
                p = pairs[pi]
                t1.dxf.text = p[0]            # 上
                t2.dxf.text = p[1]            # 下
                written.append({'sym': sym, 'terminal': '%s/%s' % (p[0], p[1])})
                pi += 1
    return {'written': written}


def complete_for_trace(paths):
    """トレース(build_sheet)前に図面を完成化して完成版パスを返す共有ヘルパ。
    完成化で端子が1つでも増えた図面のみ一時完成版に差し替え、変化の無い図面は元パスのまま使う
    (＝ブランク端子の無い盤は元ファイル＝完全不変＝回帰ゼロ)。
    戻り: (completed_paths, tmpdir|None)。tmpdir は呼び出し側が使用後に削除する(None=作成なし)。"""
    import tempfile
    paths = [p for p in (paths or []) if p]
    if not _TRACE_COMPLETE or not paths:
        return list(paths), None
    tmp = None
    out = []
    # 接触器接点の補完には型式(別シートのコイルに在る)の横断マップが要る。1回だけ収集。
    dev_type_map = _collect_dev_types(paths) if _CONTACTOR_COMPLETE else {}
    for p in paths:
        if not re.search(r'\.(dxf|DXF)$', p):
            out.append(p)
            continue
        try:
            doc = ezdxf.readfile(p)
            rel = complete_relays(doc)       # コイル等の型式端子を補完(接点は書かず不備)
            pb = complete_pushbuttons(doc) if _PUSH_COMPLETE else {'written': []}
            cc = complete_contact_blocks(doc, dev_type_map) if _CONTACTOR_COMPLETE else {'written': []}
            if rel['written'] or pb['written'] or cc['written']:
                if tmp is None:
                    tmp = tempfile.mkdtemp(prefix='htrace_')
                op = os.path.join(tmp, os.path.basename(p))
                doc.saveas(op)
                out.append(op)
            else:
                out.append(p)                # 書込0＝元ファイルそのまま(回帰ゼロ)
        except Exception:
            out.append(p)
    return out, tmp


def complete_drawings(paths, out_dir, sheet_label=None):
    """前工程「図面完成化」ステージ。paths の各DXFを完成化して out_dir に保存し、完成版パスの
    リストと集計を返す。DXF以外・完成化不要の図面もそのままコピーして完成版を揃える。
    戻り: {'paths':[完成版パス...], 'written':[...], 'defects':[{sheet,sym,pos}...]}。
    completed(完成版=永久保存版マスタ)を out_dir に生成。既存挙動は変えない独立ステージ。"""
    os.makedirs(out_dir, exist_ok=True)
    comp_paths = []
    written = []
    defects = []
    for p in paths:
        if not p:
            continue
        bn = os.path.basename(p)
        outp = os.path.join(out_dir, bn)
        if re.search(r'\.(dxf|DXF)$', bn):
            try:
                r = complete_dxf(p, outp)
                written += r['written']
                sheet = sheet_label or bn
                for d in r['defects']:
                    defects.append({'sheet': sheet, 'sym': d['sym'], 'pos': d['pos']})
            except Exception:
                shutil.copy(p, outp)
        else:
            shutil.copy(p, outp)
        comp_paths.append(outp)
    return {'paths': comp_paths, 'written': written, 'defects': defects}
