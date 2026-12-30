import contextlib
import logging
import os
import re
import shutil
from string import Template

from django.apps import apps

try:
    from confman.config import (
        BASE_WEBSITE_PATH,
        CERTIFICATE_CHAIN,
        CERTIFICATE_FILE,
        CERTIFICATE_KEY,
        JOSH_BASE_WEBSITE_PATH,
        JOSH_SUBDOMAIN_DIR,
        JOSH_SUBDOMAIN_TEMPLATE,
        SHORT_URL_DIR,
        SUBDOMAIN_DIR,
        SUBDOMAIN_TEMPLATE,
    )
except ModuleNotFoundError:
    from confman.config_defaults import (
        BASE_WEBSITE_PATH,
        CERTIFICATE_CHAIN,
        CERTIFICATE_FILE,
        CERTIFICATE_KEY,
        JOSH_BASE_WEBSITE_PATH,
        JOSH_SUBDOMAIN_DIR,
        JOSH_SUBDOMAIN_TEMPLATE,
        SHORT_URL_DIR,
        SUBDOMAIN_DIR,
        SUBDOMAIN_TEMPLATE,
    )
from confman.constants import APPROVED_STATUS, SHORTNAME_PATTERN
from generator.constants import JOSH_USER_FOLDER

# iitr.conf already has its short urls included, so that is not considered seperately in the template

logger = logging.getLogger(__name__)


def is_josh(folder):
    Folder = apps.get_model('filemanager.Folder')
    josh_folder = Folder.objects.filter(
        parent=None,
        folder_name=JOSH_USER_FOLDER,
    ).first()
    if not josh_folder:
        return False
    return folder.parent == josh_folder


def config_path(directory, name):
    """Path of the config file for name inside directory, or None when the name cannot be used."""
    if not isinstance(name, str) or not re.fullmatch(SHORTNAME_PATTERN, name):
        logger.warning('Skipping config for invalid name: %r', name)
        return None
    base = os.path.realpath(directory)
    path = os.path.join(directory, f'{name}.conf')
    if os.path.dirname(os.path.realpath(path)) != base:
        logger.warning('Skipping config outside %s: %r', directory, name)
        return None
    return path


def delete_configuration_util(instance, is_prev=False):
    shortname = instance.shortname if not is_prev else instance.prev_shortname
    folder = instance.folder
    sddir = SUBDOMAIN_DIR
    if is_josh(folder):
        sddir = JOSH_SUBDOMAIN_DIR
    sdconf = config_path(sddir, shortname)
    if not sdconf:
        return
    if not is_josh(folder):
        sd_shorturl_related_conf = config_path(SHORT_URL_DIR, shortname)
        if sd_shorturl_related_conf and os.path.exists(sd_shorturl_related_conf):
            os.remove(sd_shorturl_related_conf)

    if os.path.exists(sdconf):
        os.remove(sdconf)


class ConfigNotWritten(Exception):
    """An approved subdomain has no config file, because one could not be made for it."""


def create_subdomain_configuration(sender, instance, created, **kwargs):
    if instance.approval_status != APPROVED_STATUS or instance.folder.parent is None:
        return
    folder = instance.folder
    shortname = instance.shortname
    prev_shortname = instance.prev_shortname
    sddir = SUBDOMAIN_DIR
    if is_josh(folder):
        sddir = JOSH_SUBDOMAIN_DIR
    sdconf = config_path(sddir, shortname)
    if not sdconf:
        return

    configuration = ''
    domain_template = SUBDOMAIN_TEMPLATE if not is_josh(folder) else JOSH_SUBDOMAIN_TEMPLATE
    # Generate configuration
    try:
        with open(domain_template, 'r') as template_handle:
            template = template_handle.read()
    except OSError as e:
        logger.exception('Unable to read subdomain template: %s', domain_template)
        raise ConfigNotWritten(f'The subdomain template {domain_template} could not be read.') from e
    t = Template(template=template)

    path = folder.relative_path
    pathArr = path.split('/')
    base_path = BASE_WEBSITE_PATH

    if is_josh(folder):
        base_path = JOSH_BASE_WEBSITE_PATH

    path = base_path + '/'.join(pathArr[1:])

    try:
        homepage = instance.homepage.page.file.file_name if not is_josh(folder) else None
    except AttributeError:
        # No home page is set, or it has never been published.
        homepage = 'index.html'

    configuration += t.substitute(
        short_name=shortname,
        path=path,
        certificate_file=CERTIFICATE_FILE,
        certificate_key=CERTIFICATE_KEY,
        certificate_chain=CERTIFICATE_CHAIN,
        home_page=homepage,
    )
    # Written beside the real file and swapped in, so a failure leaves the working config as it was.
    temporary = f'{sdconf}.tmp'
    try:
        os.makedirs(sddir, exist_ok=True)
        with open(temporary, 'w') as file_handle:
            file_handle.write(configuration)
        os.replace(temporary, sdconf)
    except OSError as e:
        with contextlib.suppress(OSError):
            os.remove(temporary)
        logger.exception('Unable to write subdomain config: %s', sdconf)
        raise ConfigNotWritten(f'The subdomain config {sdconf} could not be written.') from e

    # The config under the old name goes only now that the new one is in place.
    if prev_shortname and prev_shortname != shortname:
        if not is_josh(folder):
            src = config_path(SHORT_URL_DIR, prev_shortname)
            dest = config_path(SHORT_URL_DIR, shortname)
            if src and dest and os.path.exists(src):
                shutil.copy(src, dest)
        delete_configuration_util(instance, is_prev=True)


def delete_subdomain_configuration(sender, instance, **kwargs):
    if instance.approval_status != APPROVED_STATUS:
        return
    delete_configuration_util(instance)
