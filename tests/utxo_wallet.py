"""Offline-only Playwright UI fixture for UTXO Global 0.1.3.19.

Pass a new disposable browser profile, wallet index.html, with egress, tracing,
screenshots, video, and input logging disabled. Destroy the profile after testing.
Never provide existing credentials or funds. No signing or private wallet APIs.
"""
import re
import secrets

from playwright.sync_api import expect

_HOME = 'a[href$="/pages/switch-account"]'
_NET = {'mainnet': 'Meepo Mainnet', 'testnet': 'Meepo Testnet'}
_WAIT = 15000


def _button(page, name):
    return page.get_by_role('button', name=re.compile('^' + re.escape(name) + '$', re.I))


def _home(page):
    link = page.locator(_HOME)
    link.wait_for(state='visible', timeout=_WAIT)
    return link


def _type_private(page, field, value):
    # Avoid clipboard and prevent the runner printing a Playwright fill error with the input.
    try:
        field.click(timeout=_WAIT)
        page.keyboard.insert_text(value)
    except Exception:
        raise RuntimeError('Could not enter temporary test input') from None


def onboard(page, network='testnet'):
    """Start only on a brand-new extension profile. Leave the sole initial CKB account selected."""
    if not re.fullmatch(r'chrome-extension://[a-p]{32}/index\.html(?:[?#].*)?', page.url):
        raise ValueError('Open the disposable wallet index.html first')
    if network not in _NET:
        raise ValueError('Select mainnet or testnet')
    page.bring_to_front()
    create = _button(page, 'Create Password')
    create.wait_for(state='visible', timeout=_WAIT)
    password = 'Aa9!' + secrets.token_hex(18)
    _type_private(page, page.locator('input[type=password][name=password]'), password)
    _type_private(page, page.locator('input[type=password][name=confirmPassword]'), password)
    del password
    create.click()
    _button(page, 'Restore An Existing Wallet').click(timeout=_WAIT)
    page.locator('a[href$="/pages/restore-mnemonic"]').click(timeout=_WAIT)
    page.get_by_text('Enter your Mnemonic to restore your wallet', exact=True).wait_for(timeout=_WAIT)
    entries = page.locator('input[role=combobox]')
    expect(entries).to_have_count(12, timeout=_WAIT)
    from mnemonic import Mnemonic
    fresh = Mnemonic('english').generate(128)
    _type_private(page, entries.first, fresh)
    del fresh
    page.keyboard.press('Escape')
    page.get_by_text('Enter your Mnemonic to restore your wallet', exact=True).click()
    print('CHECK wallet form', page.locator('button.btn.primary').count(),
          page.get_by_text('Continue', exact=True).count())
    page.locator('button.btn.primary').last.press('Enter', timeout=_WAIT)
    print('CHECK wallet confirmed')
    _home(page)
    select_network(page, network)


def select_network(page, network):
    """Switch through the normal network picker, using the CKB names in this wallet version."""
    target = _NET[network]
    _home(page)
    page.locator('div:has(> a[href$="/pages/switch-account"]) img[alt="icon"]').click(timeout=_WAIT)
    page.get_by_text('Nervos', exact=True).click(timeout=_WAIT)
    page.get_by_text(target, exact=True).click(timeout=_WAIT)
    page.locator('img[alt="' + target + '"].block').wait_for(state='attached', timeout=_WAIT)
    page.go_back(timeout=_WAIT)
    _home(page)


def add_account(page, name):
    """Create another account on the active network and wait for it to be the active account."""
    if not re.fullmatch(r'[a-zA-Z0-9_-][a-zA-Z0-9 _-]{0,13}', name):
        raise ValueError('Provide a unique 1–14 character test label')
    _home(page).click()
    page.locator('a[href$="/pages/create-new-account"]').click(timeout=_WAIT)
    # The account form asynchronously sets its suggested name after rendering.
    field = page.locator('input[name=name]')
    expect(field).to_have_value(re.compile(r'Account [0-9]+'), timeout=_WAIT)
    field.fill(name)
    expect(field).to_have_value(name)
    page.locator('button.btn.primary').last.press('Enter', timeout=_WAIT)
    link = _home(page)
    if name not in link.text_content():
        page.reload()
        if name not in _home(page).text_content():
            select_account(page, name)
    expect(_home(page)).to_contain_text(name, timeout=_WAIT)


def select_account(page, name):
    _home(page).click()
    page.get_by_text(name, exact=True).click(timeout=_WAIT)
    expect(_home(page)).to_contain_text(name, timeout=_WAIT)


def address(page):
    """Return only the public CKB address exposed by the Receive screen, then return Home."""
    _home(page)
    page.get_by_text('Receive', exact=True).first.click(timeout=_WAIT)
    page.wait_for_url(re.compile(r'/pages/receive/ck[bt]1[a-z0-9]+$'), timeout=_WAIT)
    public_address = page.url.rsplit('/', 1)[-1]
    page.go_back(timeout=_WAIT)
    _home(page)
    return public_address
