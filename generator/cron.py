import logging
import os
import subprocess

from chakra_backend.settings import BASE_DIR
from generator.models import XMLPage
from generator.utils.parse_xml import parse_xml_file
from generator.utils.transpiler import generate_html, get_html_path_from_xml_path

logger = logging.getLogger(__name__)


def my_scheduled_job():
    sh_script = os.path.join(BASE_DIR, 'tmp_clear.sh')
    subprocess.call(['sh', sh_script])


def notice_list_publish_cron():
    """
    Cron function to dynamically publish noticelist pages after every 12 hours

    """

    for xml_page_obj in XMLPage.objects.all():
        if xml_page_obj.file is None:
            continue

        try:
            tree = parse_xml_file(xml_page_obj.file.path)
            root = tree.getroot()

            if root.find('.//NoticeList') is not None:
                html_path = get_html_path_from_xml_path(
                    xml_page_obj.file.path,
                )
                generate_html(xml_page_obj.file.path, html_path, False)
        except Exception:
            logger.exception('Could not regenerate page %s (%s)', xml_page_obj.pk, xml_page_obj.file.path)
