from app.answer_engine.llm.claim_validator import TIMED_HEADING
from app.ingestion.normalization.markdown_normalizer import is_navigation_only_note, is_source_reference_note
from app.retrieval.complete_lists import list_request
from app.retrieval.query_planner_v1 import without_process_comparison
from app.retrieval.section_scope import section_scope
from app.trial.concise_extract import concise_text


def test_process_comparison_does_not_replace_actual_comparison():
    assert without_process_comparison('对比图纸及方案，提出审核意见') == '提出审核意见'
    assert without_process_comparison('对比图纸及方案有什么区别？') == '对比图纸及方案有什么区别？'


def test_timed_heading_remains_a_separate_qualification():
    assert TIMED_HEADING.fullmatch('审核时限（3个工作日内）')
    assert not TIMED_HEADING.fullmatch('一般标题')


def test_link_only_note_is_not_confused_with_fact_prose():
    link = '# 示例\n[原件](file:///synthetic/demo.pdf)'
    assert is_navigation_only_note(link)
    assert not is_navigation_only_note(link + '\n正文需要独立核实。')
    assert is_source_reference_note('# 示例\n**来源**：[原件](file:///synthetic/demo.pdf)')


def test_section_scope_and_count_are_not_invented():
    assert section_scope('暖通施工图管控', {'heading_path': '暖通专业 > 初步设计'})['design_stage'] == 'MISMATCH'
    assert list_request('项目十三个管理动作有哪些？')['expected_count'] == 13
    assert list_request('第十三项原文是什么？') is None


def test_empty_label_uses_only_next_paragraph_and_time_is_not_a_label():
    text = '谁组织：\n甲部门负责组织。\n谁编制：\n乙部门负责。'
    assert concise_text(text, '谁组织？') == ('谁组织：\n甲部门负责组织。', 'EXPLICIT_ACTOR_BLOCK')
    assert concise_text('时间：14:30\n地点：会议室', '时间是什么？')[0] == '时间：14:30'
