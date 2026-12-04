"""Exercise dropdowns through their visible labels and keyboard controls."""

import re

from playwright.sync_api import expect


def choose_option(trigger, label):
    trigger.click()
    trigger.page.get_by_role("option", name=label, exact=True).click()


def choose_language(trigger, locale):
    names = {"en": "English", "ru": "Русский", "zh-CN": "简体中文"}
    choose_option(trigger, names[locale])


def choose_group(trigger, name):
    choose_option(trigger, re.compile("^" + re.escape(name) + " · "))


def expect_options(trigger, labels):
    trigger.scroll_into_view_if_needed()
    field = trigger.bounding_box()
    trigger.click()
    menu = trigger.page.get_by_role("listbox")
    expect(menu.get_by_role("option")).to_have_text(labels)
    popup = menu.bounding_box()
    assert abs(popup["x"] - field["x"]) <= 1
    assert abs(popup["width"] - field["width"]) <= 1
    trigger.page.keyboard.press("Escape")
    expect(trigger).to_be_focused()
