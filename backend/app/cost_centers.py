from __future__ import annotations

import unicodedata
from typing import Any, NamedTuple


class _Employee(NamedTuple):
    number: int
    name: str
    foreign_name: str
    business_subject: str
    business_unit: str
    cost_center: str
    department: str
    position: str
    position_translation: str


_EMPLOYEES = (
    _Employee(1, "周雅慧", "Wendy", "东莞星铭", "FC中心", "集团财务中心",
              "FC–财务中心", "会计实习生", "Pasante de contabilidad"),
    _Employee(2, "张海立", "Zhanghaili", "悦为智能", "施鸣坤", "悦为智能",
              "开发部门", "开发工程师", "Ingeniero de desarrollo"),
    _Employee(3, "邹琼", "June Zou", "东莞星铭", "FC中心", "集团财务中心",
              "FC–财务中心", "出纳专员", "Cajero Corporativo"),
    _Employee(4, "陈傲翔", "Austin", "广州凌翔", "翟泽洋", "柠檬树50%+凌翔50%",
              "运营部", "店铺运营专员", "Asociado de operaciones de tienda"),
    _Employee(5, "吕慧如", "Ashley", "东莞星铭", "HR中心", "集团人力中心",
              "HR–人力资源中心", "人力资源专员", "Especialista en recursos humanos"),
    _Employee(6, "黄海森", "Hayden", "悦为智能", "施鸣坤", "悦为智能",
              "开发部门", "开发工程师", "Ingeniero de desarrollo"),
    _Employee(7, "曹舒婷", "Paloma", "悦为智能", "施鸣坤", "悦为智能",
              "开发部门", "开发工程师", "Ingeniero de desarrollo"),
    _Employee(8, "周文杰", "Zhou", "悦为智能", "施鸣坤", "悦为智能",
              "开发部门", "开发工程师", "Ingeniero de desarrollo"),
    _Employee(9, "何慕芸", "Muyun", "悦为智能", "施鸣坤", "悦为智能",
              "开发部门", "开发工程师", "Ingeniero de desarrollo"),
    _Employee(10, "彭坤", "Peng", "悦为智能", "施鸣坤", "悦为智能",
              "开发部门", "开发工程师", "Ingeniero de desarrollo"),
    _Employee(11, "殷镇源", "Navi", "拉丁购", "殷镇源", "拉丁购",
              "运营部", "店铺运营专员", "Asociado de operaciones de tienda"),
    _Employee(12, "尹桂仪", "Ella", "悦为智能", "HR中心", "集团人力中心",
              "HR–人力资源中心", "人力资源经理", "Gerente De RH"),
    _Employee(13, "吴嘉淇", "Keira", "东莞星铭", "FC中心", "集团财务中心",
              "FC–财务中心", "总账会计", "General Ledger Accountant"),
    _Employee(14, "施鸣坤", "Mink", "悦为智能", "施鸣坤", "悦为智能",
              "CEO", "子公司总经理", "悦为智能CEO"),
    _Employee(15, "陈宇昂", "Alec", "拉丁购", "陈宇昂", "拉丁购",
              "运营部", "店铺运营专员", "Asociado de operaciones de tienda"),
    _Employee(16, "翟泽洋", "Young", "广州凌翔", "翟泽洋", "广州凌翔/柠檬树",
              "PD&PM", "PD&SCM体系工程师", "PD & SCM System Engineer"),
    _Employee(17, "李仲华", "Leo", "广州凌翔", "李仲华", "广州凌翔",
              "PD&PH", "采购工程师", "Purchasing Engineer"),
    _Employee(18, "李俊锋", "Newman", "广州凌翔", "李俊锋", "广州凌翔",
              "PD&PM", "项目工程师", "Project Engineer"),
    _Employee(19, "周汉军", "Tony", "东莞星铭", "YW MOLDES/UV", "YW MOLDES 80%/UV IMPRESION 20%",
              "CEO", "子公司总经理", "YW MOLDES/UV CEO"),
    _Employee(20, "周汉琴", "Tiffany", "悦为集团", "CEO办公室", "凌翔50%+星铭50%",
              "CEO", "集团公司总经理", "悦为集团CEO"),
    _Employee(21, "周悦", "Luis", "悦为集团", "CEO办公室", "悦为智能50%+柠檬树50%",
              "BOD–董事会", "集团董事长", "Chairman"),
)

COST_CENTERS = tuple(employee._asdict() for employee in _EMPLOYEES)


def _name_key(name: str) -> str:
    return "".join(unicodedata.normalize("NFKC", name).casefold().split())


def _index_business_units() -> dict[str, str]:
    matches: dict[str, set[str]] = {}
    for employee in _EMPLOYEES:
        name, foreign_name = employee.name, employee.foreign_name
        aliases = (name, foreign_name, name + foreign_name, foreign_name + name,
                   f"{name}({foreign_name})", f"{foreign_name}({name})")
        for alias in aliases:
            matches.setdefault(_name_key(alias), set()).add(employee.business_unit)
    return {key: next(iter(units)) for key, units in matches.items() if len(units) == 1}


_BUSINESS_UNITS = _index_business_units()


def business_unit_for_applicant(name: Any) -> str | None:
    return _BUSINESS_UNITS.get(_name_key(name)) if isinstance(name, str) else None


def effective_request_applicant(record: dict[str, Any]) -> str | None:
    applicant = record.get("applicant")
    if applicant is not None:
        return applicant
    raw_extra = record.get("raw_extra")
    if isinstance(raw_extra, dict):
        external_source = raw_extra.get("external_source")
        if isinstance(external_source, dict):
            return external_source.get("applicant")
    return None
