import argparse
import datetime
import json
import os
import ssl
import urllib.error
import urllib.parse
import urllib.request

import comm_util
import log_util
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

logger = log_util.logger

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SHOT_DIR = 'shot'
SHOT_DIR_PATH = os.path.join(BASE_DIR, SHOT_DIR)
DEFAULT_SCREENSHOT_PREFIX = 'pihole'
MAX_SCREENSHOT_FILES = 12

VERSION_AUTO = 'auto'
VERSION_V5 = 'v5'
VERSION_V6 = 'v6'
V6_CHART_IDS = ['queryOverTimeChart', 'clientsChart', 'queryTypePieChart', 'forwardDestinationPieChart']
API_PROBE_TIMEOUT = 5


def get_chrome_path():
    chrome_candidates = []
    if comm_util.is_linux_sys():
        chrome_candidates = [
            '/usr/bin/google-chrome',
            '/usr/bin/google-chrome-stable',
            '/usr/bin/google-chrome-beta',
            '/usr/lib/chromium/chromium',
            '/opt/google/chrome/chrome',
            '/opt/google/chrome-beta/chrome',
            '/snap/bin/chromium',
        ]
    elif comm_util.is_macos_sys():
        chrome_candidates = [
            '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
            '/Applications/Google Chrome Beta.app/Contents/MacOS/Google Chrome Beta',
        ]
    elif comm_util.is_windows_sys():
        local_app_data = os.environ.get('LOCALAPPDATA', '')
        program_files = os.environ.get('PROGRAMFILES', 'C:/Program Files')
        program_files_x86 = os.environ.get('PROGRAMFILES(X86)', 'C:/Program Files (x86)')
        chrome_candidates = [
            os.path.join(program_files, 'Google/Chrome/Application/chrome.exe'),
            os.path.join(program_files, 'Google/Chrome Beta/Application/chrome.exe'),
            os.path.join(program_files_x86, 'Google/Chrome/Application/chrome.exe'),
            os.path.join(program_files_x86, 'Google/Chrome Beta/Application/chrome.exe'),
            os.path.join(local_app_data, 'Google/Chrome/Application/chrome.exe'),
            os.path.join(local_app_data, 'Google/Chrome Beta/Application/chrome.exe'),
        ]

    for chrome_path in chrome_candidates:
        if os.path.isfile(chrome_path):
            return chrome_path

    return None


def build_screenshot_path():
    timestamp = datetime.datetime.now().strftime('%y%m%d%H%M%S')
    file_name = '%s-%s.png' % (DEFAULT_SCREENSHOT_PREFIX, timestamp)
    return os.path.join(SHOT_DIR_PATH, file_name)


def prepare_runtime_environment():
    if not os.path.isdir(SHOT_DIR_PATH):
        logger.info('Make directory [%s]', SHOT_DIR_PATH)
        os.makedirs(SHOT_DIR_PATH, exist_ok=True)


def cleanup_old_screenshots(limit=MAX_SCREENSHOT_FILES):
    if not os.path.isdir(SHOT_DIR_PATH):
        return

    file_prefix = '%s-' % DEFAULT_SCREENSHOT_PREFIX
    screenshot_files = []
    for file_name in os.listdir(SHOT_DIR_PATH):
        if not file_name.startswith(file_prefix) or not file_name.endswith('.png'):
            continue

        timestamp = file_name[len(file_prefix):-4]
        if len(timestamp) != 12 or not timestamp.isdigit():
            logger.debug('Skip cleanup for file with unexpected name [%s]', file_name)
            continue

        screenshot_files.append(file_name)

    if len(screenshot_files) <= limit:
        return

    screenshot_files.sort(reverse=True)
    files_to_delete = screenshot_files[limit:]
    for file_name in files_to_delete:
        file_path = os.path.join(SHOT_DIR_PATH, file_name)
        if os.path.isfile(file_path):
            logger.info('Remove old screenshot [%s]', file_path)
            os.remove(file_path)


def wait_page_ready(page):
    try:
        page.wait_for_load_state('networkidle', timeout=5000)
    except PlaywrightTimeoutError:
        logger.debug('Wait for network idle timed out, continue with current page state.')
    page.wait_for_timeout(1000)


def wait_charts_v5(page):
    try:
        page.wait_for_function(
            """
            () => {
                const visible = el => {
                    if (!el) {
                        return false;
                    }
                    const style = window.getComputedStyle(el);
                    return style.display !== 'none' && style.visibility !== 'hidden' && style.opacity !== '0';
                };
                const chartReady = chart => chart && chart.data && chart.data.labels && chart.data.labels.length > 0;
                const timelineOverlay = document.querySelector('#queries-over-time .overlay');
                const clientsOverlay = document.querySelector('#clients .overlay');
                return !visible(timelineOverlay)
                    && !visible(clientsOverlay)
                    && chartReady(window.timeLineChart)
                    && (!document.getElementById('clientsChart') || chartReady(window.clientsChart));
            }
            """,
            timeout=10000,
        )
    except PlaywrightTimeoutError:
        logger.debug('Wait for dashboard charts timed out, continue with current chart state.')

    page.evaluate(
        """
        async () => {
            const nextFrame = () => new Promise(resolve => requestAnimationFrame(resolve));
            const refreshChart = chart => {
                if (!chart) {
                    return;
                }
                if (typeof chart.resize === 'function') {
                    chart.resize();
                }
                if (typeof chart.update === 'function') {
                    try {
                        chart.update('none');
                    } catch (error) {
                        try {
                            chart.update(0);
                        } catch (error) {
                            chart.update();
                        }
                    }
                }
            };

            window.dispatchEvent(new Event('resize'));
            await nextFrame();
            [window.timeLineChart, window.clientsChart].forEach(refreshChart);
            await nextFrame();
            await nextFrame();
        }
        """
    )


def wait_charts_v6(page):
    chart_ids = json.dumps(V6_CHART_IDS)
    try:
        page.wait_for_function(
            """
            () => {
                const ids = %s;
                const chartReady = id => {
                    const canvas = document.getElementById(id);
                    if (!canvas || !window.Chart || typeof window.Chart.getChart !== 'function') {
                        return false;
                    }
                    const chart = window.Chart.getChart(canvas);
                    return !!(chart && chart.data && chart.data.labels && chart.data.labels.length > 0);
                };
                const hidden = element => {
                    const style = window.getComputedStyle(element);
                    const rect = element.getBoundingClientRect();
                    return style.display === 'none' || style.visibility === 'hidden'
                        || style.opacity === '0' || rect.width === 0 || rect.height === 0;
                };
                const overlays = Array.from(document.querySelectorAll('.content-wrapper .overlay'));
                return ids.every(chartReady) && overlays.every(hidden);
            }
            """ % chart_ids,
            timeout=15000,
        )
    except PlaywrightTimeoutError:
        logger.debug('Wait for dashboard charts timed out, continue with current chart state.')

    # v6 uses chartjs-plugin-deferred, charts below the fold only start drawing once they appear.
    page.evaluate(
        """
        async () => {
            const step = 400;
            const pause = () => new Promise(resolve => setTimeout(resolve, 150));
            for (let y = 0; y <= document.documentElement.scrollHeight; y += step) {
                window.scrollTo(0, y);
                await pause();
            }
            window.scrollTo(0, 0);
        }
        """
    )

    page.evaluate(
        """
        async () => {
            const ids = %s;
            const nextFrame = () => new Promise(resolve => requestAnimationFrame(resolve));
            const refreshChart = chart => {
                if (!chart) {
                    return;
                }
                if (typeof chart.resize === 'function') {
                    chart.resize();
                }
                if (typeof chart.update === 'function') {
                    try {
                        chart.update('none');
                    } catch (error) {
                        chart.update();
                    }
                }
            };

            window.dispatchEvent(new Event('resize'));
            await nextFrame();
            ids.forEach(id => {
                const canvas = document.getElementById(id);
                const chart = canvas && window.Chart && typeof window.Chart.getChart === 'function'
                    ? window.Chart.getChart(canvas)
                    : null;
                refreshChart(chart);
            });
            await nextFrame();
            await nextFrame();
        }
        """ % chart_ids
    )

    page.wait_for_timeout(500)


def is_login_page(page):
    password_selectors = [
        'input[type="password"]',
        'input[name="pw"]',
        'input[name="password"]',
        'input#current-password',
    ]
    for selector in password_selectors:
        password_input = page.locator(selector)
        if password_input.count() > 0 and password_input.first.is_visible():
            logger.info('Detected login page by selector [%s]', selector)
            return True

    return False


def is_dashboard_v5(page):
    dashboard_selectors = [
        'a[href="index.php"]:has-text("Dashboard")',
        'text="Total queries"',
        'text="Queries Blocked"',
    ]
    for selector in dashboard_selectors:
        dashboard_element = page.locator(selector)
        if dashboard_element.count() > 0 and dashboard_element.first.is_visible():
            logger.info('Detected dashboard page by selector [%s]', selector)
            return True

    return False


def is_dashboard_v6(page):
    if page.locator('body.logged-in').count() == 0:
        logger.info('Body class [logged-in] was not found.')
        return False

    dashboard_selectors = [
        'canvas#queryOverTimeChart',
        'a[href="/admin/"]:has-text("Dashboard")',
    ]
    for selector in dashboard_selectors:
        dashboard_element = page.locator(selector)
        if dashboard_element.count() == 0 or not dashboard_element.first.is_visible():
            logger.info('Dashboard element was not found by selector [%s]', selector)
            return False

        logger.info('Detected dashboard element by selector [%s]', selector)

    return True


def login_v5(page, pihole_password):
    if not is_login_page(page):
        logger.info('Login page not detected, continue to screenshot.')
        return False

    password_selectors = [
        'input[type="password"]',
        'input[name="pw"]',
        'input[name="password"]',
        'input#current-password',
    ]
    password_input = None
    for selector in password_selectors:
        locator = page.locator(selector)
        if locator.count() > 0 and locator.first.is_visible():
            password_input = locator.first
            break

    if password_input is None:
        raise RuntimeError('Login page detected but password input was not found.')

    logger.info('Fill Pi-hole password.')
    password_input.fill(pihole_password)

    remember_me_checkbox = page.locator('input[name="persistentlogin"], input#logincookie')
    remember_me_label = page.locator('label:has-text("Remember me for 7 days")')
    if remember_me_checkbox.count() > 0 and remember_me_checkbox.first.is_visible():
        if not remember_me_checkbox.first.is_checked():
            logger.info('Enable persistent login option.')
            if remember_me_label.count() > 0 and remember_me_label.first.is_visible():
                remember_me_label.first.click()

            if not remember_me_checkbox.first.is_checked():
                remember_me_checkbox.first.evaluate(
                    """node => {
                        node.checked = true;
                        node.dispatchEvent(new Event('input', { bubbles: true }));
                        node.dispatchEvent(new Event('change', { bubbles: true }));
                    }"""
                )

            if not remember_me_checkbox.first.is_checked():
                raise RuntimeError('Remember me checkbox was found but could not be enabled.')

    submit_selectors = [
        'button[type="submit"]',
        'input[type="submit"]',
        'button:has-text("Log in")',
        'button:has-text("Login")',
    ]
    submitted = False
    for selector in submit_selectors:
        submit_button = page.locator(selector)
        if submit_button.count() > 0 and submit_button.first.is_visible():
            logger.info('Submit login form by selector [%s]', selector)
            submit_button.first.click()
            submitted = True
            break

    if not submitted:
        logger.info('Submit login form by pressing Enter in password field.')
        password_input.press('Enter')

    wait_page_ready(page)
    return True


def login_v6(page, pihole_password):
    if not is_login_page(page):
        logger.info('Login page not detected, continue to screenshot.')
        return False

    password_selectors = [
        'input#current-password',
        'input[type="password"]',
    ]
    password_input = None
    for selector in password_selectors:
        locator = page.locator(selector)
        if locator.count() > 0 and locator.first.is_visible():
            password_input = locator.first
            break

    if password_input is None:
        raise RuntimeError('Login page detected but password input was not found.')

    logger.info('Fill Pi-hole password.')
    password_input.fill(pihole_password)

    submit_selectors = [
        'button[type="submit"]',
        'input[type="submit"]',
        'button:has-text("Log in")',
    ]
    submitted = False
    for selector in submit_selectors:
        submit_button = page.locator(selector)
        if submit_button.count() > 0 and submit_button.first.is_visible():
            logger.info('Submit login form by selector [%s]', selector)
            submit_button.first.click()
            submitted = True
            break

    if not submitted:
        logger.info('Submit login form by pressing Enter in password field.')
        password_input.press('Enter')

    wait_page_ready(page)
    try:
        page.wait_for_selector('body.logged-in', timeout=10000)
    except PlaywrightTimeoutError:
        logger.debug('Wait for logged-in body class timed out.')

    return True


def has_visible_element(page, selector):
    locator = page.locator(selector)
    return locator.count() > 0 and locator.first.is_visible()


def probe_version_by_api(pihole_url):
    parsed_url = urllib.parse.urlsplit(pihole_url)
    if not parsed_url.scheme or not parsed_url.netloc:
        logger.debug('Cannot build version probe url from [%s]', pihole_url)
        return None

    probe_url = urllib.parse.urlunsplit(
        (parsed_url.scheme, parsed_url.netloc, '/api/info/version', '', ''))
    ssl_context = ssl.create_default_context()
    ssl_context.check_hostname = False
    ssl_context.verify_mode = ssl.CERT_NONE

    request = urllib.request.Request(probe_url, headers={'Accept': 'application/json'})
    try:
        with urllib.request.urlopen(request, timeout=API_PROBE_TIMEOUT,
                                    context=ssl_context) as response:
            status = response.status
            content_type = response.headers.get('Content-Type', '')
    except urllib.error.HTTPError as error:
        status = error.code
        content_type = error.headers.get('Content-Type', '') if error.headers else ''
    except (urllib.error.URLError, OSError) as error:
        logger.debug('Version probe failed for [%s]: %s', probe_url, error)
        return None

    is_json = 'json' in content_type.lower()
    logger.info('Version probe [%s] returned status [%s], content-type [%s]',
                probe_url, status, content_type)

    if status in (200, 401) and is_json:
        return VERSION_V6

    if status == 404 or not is_json:
        return VERSION_V5

    return None


def detect_pihole_version(page, pihole_url, forced_version=VERSION_AUTO):
    if forced_version in (VERSION_V5, VERSION_V6):
        logger.info('Use forced Pi-hole version [%s]', forced_version)
        return forced_version

    page_url = page.url.rstrip('/')
    v6_markers = {
        'body.page-login': has_visible_element(page, 'body.page-login'),
        'input#current-password': has_visible_element(page, 'input#current-password'),
        'a[href="/admin/"]': has_visible_element(page, 'a[href="/admin/"]'),
        'url /admin/login': page_url.endswith('/admin/login'),
    }
    v5_markers = {
        'input[name="pw"]': has_visible_element(page, 'input[name="pw"]'),
        'a[href="index.php"]': has_visible_element(page, 'a[href="index.php"]'),
        'url login.php': page_url.endswith('login.php'),
    }
    v6_hits = [name for name, matched in v6_markers.items() if matched]
    v5_hits = [name for name, matched in v5_markers.items() if matched]
    logger.info('Version markers, v6: %s, v5: %s', v6_hits, v5_hits)

    if v6_hits and not v5_hits:
        return VERSION_V6

    if v5_hits and not v6_hits:
        return VERSION_V5

    logger.info('Version markers are inconclusive, probe version API.')
    api_version = probe_version_by_api(pihole_url)
    if api_version is not None:
        return api_version

    raise RuntimeError(
        'Could not detect Pi-hole version for [%s]. Use --version v5 or --version v6.' % pihole_url)


def capture_pihole_admin_page(pihole_url, pihole_password, version=VERSION_AUTO):
    prepare_runtime_environment()

    chrome_path = get_chrome_path()
    if chrome_path is None:
        raise RuntimeError('Google Chrome was not found on this machine.')

    logger.info('Use Chrome [%s]', chrome_path)
    logger.info('Open [%s]', pihole_url)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=chrome_path,
            headless=True,
            args=['--no-sandbox', '--disable-dev-shm-usage'],
        )
        context = browser.new_context(
            ignore_https_errors=True,
            viewport={'width': 1600, 'height': 1000},
            device_scale_factor=1.5,
        )
        page = context.new_page()

        page.goto(pihole_url, wait_until='domcontentloaded')
        wait_page_ready(page)

        pihole_version = detect_pihole_version(page, pihole_url, version)
        logger.info('Detected Pi-hole version [%s]', pihole_version)

        if pihole_version == VERSION_V6:
            login_v6(page, pihole_password)
            dashboard_detected = is_dashboard_v6(page)
            wait_charts = wait_charts_v6
        else:
            login_v5(page, pihole_password)
            dashboard_detected = is_dashboard_v5(page)
            wait_charts = wait_charts_v5

        if not dashboard_detected:
            raise RuntimeError(
                'Pi-hole dashboard was not detected before screenshot. Current URL: [%s], title: [%s]'
                % (page.url, page.title())
            )

        logger.info('Dashboard detected, wait 3s before screenshot.')
        page.wait_for_timeout(3000)
        wait_charts(page)

        screenshot_path = build_screenshot_path()
        logger.info('Save full page screenshot to [%s]', screenshot_path)
        page.screenshot(path=screenshot_path, full_page=True)
        logger.info('Screenshot saved: [%s]', screenshot_path)

        context.close()
        browser.close()

    cleanup_old_screenshots()

    return screenshot_path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--url', dest='pihole_url', required=True,
                        help='url of pihole, for example http://192.168.1.1/pihole/admin/')
    parser.add_argument('--pswd', dest='pihole_password', required=True,
                        help='password for pihole')
    parser.add_argument('--version', dest='pihole_version', default=VERSION_AUTO,
                        choices=[VERSION_AUTO, VERSION_V5, VERSION_V6],
                        help='pihole web version, auto detection by default')

    args = vars(parser.parse_args())
    # logger.debug('args\n%s', comm_util.pprint_dict_to_string(args))

    logger.info('PiHoleShot go!')

    pihole_url = args['pihole_url']
    pihole_password = args['pihole_password']
    pihole_version = args['pihole_version']

    capture_pihole_admin_page(pihole_url, pihole_password, pihole_version)


if __name__ == '__main__':
    main()
