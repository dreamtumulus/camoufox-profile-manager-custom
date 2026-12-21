"""Protocol guidance and literal credential handling in both user-facing forms."""

import unittest

from playwright.sync_api import expect
from select_field import choose_language
from stage_one_ui import DesktopUI


class ProxyProtocolUI(DesktopUI):
    def test_library_blocks_unsupported_socks_auth_before_a_write_and_preserves_literal_credentials(self):
        self.open_proxy_library()
        self.page.get_by_role('button',name='New proxy',exact=True).click()
        dialog=self.page.get_by_role('dialog',name='New library proxy')
        dialog.get_by_label('Name',exact=True).fill('Literal proxy')
        dialog.get_by_label('Server',exact=True).fill('proxy.example:1080')
        dialog.get_by_label('Type',exact=True).select_option('socks4')
        dialog.get_by_label('Username',exact=True).fill(' user ')
        dialog.get_by_label('Password (optional)',exact=True).fill(' password ')
        expect(dialog.get_by_role('alert')).to_contain_text('SOCKS4 credentials are not supported')
        expect(dialog.get_by_role('button',name='Create proxy',exact=True)).to_be_disabled()
        dialog.get_by_label('Type',exact=True).select_option('socks5')
        dialog.get_by_role('button',name='Create proxy',exact=True).click()
        expect(dialog).to_have_count(0)
        import json
        writes=[json.loads(body) for method,path,body in self.calls if method=='POST' and path=='/proxies']
        self.assertEqual(len(writes),1)
        self.assertEqual((writes[0]['username'],writes[0]['password']),(' user ',' password '))

    def test_profile_preserves_literal_socks_credentials_and_rejects_byte_overflow(self):
        self.page.goto(self.origin+'/')
        self.page.get_by_role('button',name='New profile',exact=True).click()
        dialog=self.page.get_by_role('dialog',name='New profile')
        dialog.get_by_label('Name',exact=True).fill('Literal profile')
        dialog.get_by_label('Type',exact=True).select_option('socks5')
        dialog.get_by_label('Server',exact=True).fill('proxy.example:1080')
        dialog.get_by_label('Username',exact=True).fill('界'*86)
        dialog.get_by_label('Password',exact=True).fill(' password ')
        expect(dialog.get_by_role('alert')).to_contain_text('1–255 UTF-8 bytes')
        expect(dialog.get_by_role('button',name='Create profile',exact=True)).to_be_disabled()
        dialog.get_by_label('Username',exact=True).fill(' user ')
        dialog.get_by_role('button',name='Create profile',exact=True).click()
        expect(dialog).to_have_count(0)
        import json
        writes=[json.loads(body) for method,path,body in self.calls if method=='POST' and path=='/profiles']
        self.assertEqual((writes[0]['proxy_config']['username'],writes[0]['proxy_config']['password']),(' user ',' password '))

    def test_profile_full_proxy_address_autofills_on_create(self):
        self.page.goto(self.origin+'/')
        self.page.get_by_role('button',name='New profile',exact=True).click()
        dialog=self.page.get_by_role('dialog',name='New profile')
        dialog.get_by_label('Name',exact=True).fill('Pasted proxy')
        address=dialog.get_by_label('Full proxy address (auto-fill)',exact=True)
        address.fill('http://bad')
        address.blur()
        expect(dialog.get_by_role('alert')).to_contain_text('Enter a valid full proxy address')
        expect(dialog.get_by_role('button',name='Create profile',exact=True)).to_be_disabled()
        address.fill('socks5://proxy.example:1080:alpha:secret')
        expect(dialog.get_by_label('Type',exact=True)).to_have_value('socks5')
        expect(dialog.get_by_label('Server',exact=True)).to_have_value('proxy.example:1080')
        expect(dialog.get_by_label('Username',exact=True)).to_have_value('alpha')
        expect(dialog.get_by_label('Password',exact=True)).to_have_value('secret')
        dialog.get_by_role('button',name='Create profile',exact=True).click()
        expect(dialog).to_have_count(0)
        import json
        writes=[json.loads(body) for method,path,body in self.calls if method=='POST' and path=='/profiles']
        self.assertEqual(writes[0]['proxy_config'],{'type':'socks5','server':'proxy.example:1080','username':'alpha','password':'secret'})

    def test_profile_full_proxy_address_autofills_on_edit(self):
        self.profiles=[{'id':'existing','name':'Existing','status':'active','browser_settings':{'os':'windows','screen':'1920x1080'},'proxy_config':{'type':'http','server':'old.example:8080','username':'old','password':'old'},'created_at':'2026-01-01T00:00:00Z','row_version':0}]
        self.page.goto(self.origin+'/')
        self.page.get_by_role('button',name='Actions for Existing',exact=True).click()
        self.page.get_by_role('menuitem',name='Edit',exact=True).click()
        dialog=self.page.get_by_role('dialog',name='Edit profile')
        dialog.get_by_label('Full proxy address (auto-fill)',exact=True).fill('alpha:secret:new.example:3128')
        expect(dialog.get_by_label('Type',exact=True)).to_have_value('http')
        expect(dialog.get_by_label('Server',exact=True)).to_have_value('new.example:3128')
        expect(dialog.get_by_label('Username',exact=True)).to_have_value('alpha')
        expect(dialog.get_by_label('Password',exact=True)).to_have_value('secret')
        dialog.get_by_role('button',name='Save changes',exact=True).click()
        expect(dialog).to_have_count(0)
        import json
        writes=[json.loads(body) for method,path,body in self.calls if method=='PUT' and path=='/profiles/existing']
        self.assertEqual(writes[0]['proxy_config'],{'type':'http','server':'new.example:3128','username':'alpha','password':'secret'})

    def test_chinese_socks4_guidance_explains_remote_dns_and_limits(self):
        self.page.set_viewport_size({'width':375,'height':812})
        self.open_proxy_library()
        choose_language(self.page.get_by_label('Language',exact=True), 'zh-CN')
        self.page.get_by_role('button',name='新建代理',exact=True).click()
        self.page.get_by_label('类型',exact=True).select_option('socks4')
        expect(self.page.get_by_text('SOCKS4 使用远程 DNS（SOCKS4a）。不支持用户名/密码认证和 IPv6 目标地址；需要这些功能时请使用 SOCKS5。',exact=True)).to_be_visible()
        dialog=self.page.get_by_role('dialog',name='新建代理')
        self.assertLessEqual(dialog.evaluate('(element) => element.scrollWidth'),dialog.evaluate('(element) => element.clientWidth'))


if __name__=='__main__':
    suite=unittest.TestSuite(ProxyProtocolUI(name) for name in ProxyProtocolUI.__dict__ if name.startswith('test_'))
    result=unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(not result.wasSuccessful())
