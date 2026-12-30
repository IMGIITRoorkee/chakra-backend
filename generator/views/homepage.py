from collections import namedtuple

from django.contrib.contenttypes.models import ContentType
from django.db.models import Q
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from chakra_auth.constants import NODE_MAINTAINER, PAGE_MAINTAINER
from chakra_auth.models import Permission
from generator.utils.validnodes_config import VALID_CHILDREN


class HomePageView(APIView):
    permission_classes = [IsAuthenticated]
    valid_roles = [NODE_MAINTAINER, PAGE_MAINTAINER]
    MAX_FOLDER_DEPTH = 10

    # We create a named tuple to store the (xml_page, can_duplicate) tuple. We do this
    # because the tuple is unique when the xml page is unique

    BaseXMLPageTuple = namedtuple('BaseXMLPageTuple', ['xml_page', 'can_duplicate'])

    class XMLPageTuple(BaseXMLPageTuple):
        def __hash__(self):
            return hash(self.xml_page)

        def __eq__(self, other):
            return self.xml_page == other.xml_page

    def add_key(self, elements: list, value: list):
        """
        Dynamically create nested dictionary with the specified folder_name array
        """
        result = {}
        if len(elements) > 1:
            result[elements[0]] = self.add_key(elements[1:], value[1:])
            result['folder_name'] = value[0]
            result['child_node'] = []
        else:
            result[elements[0]] = value[0]
            result['child_node'] = []
        return result

    def search(self, dt: dict, val: list, file):
        """
        Search for a nested level to append child_node, returns False if no such nested structure exists
        """
        cnt = 0
        mydt = dt
        if len(dt.keys()) == 0:
            return False
        while isinstance(mydt, dict):
            if mydt.get('folder_name') is not None:
                if mydt['folder_name'] != val[cnt]:
                    return False
            elif mydt['parent_node'] != val[cnt]:
                return False
            cnt += 1
            if cnt >= len(val):
                mydt['child_node'].append(file)
                break
            mydt = mydt['parent_node']

        return cnt >= len(val)

    def searchChildNode(self, lt: list, val: list, file):
        for mydict in lt:
            if self.search(mydict, val[::-1], file):
                return True
        return False

    def get_files(self, parent, files: set):
        for item in parent.files.all():
            if self.xml_from_file(item) is not None:
                files.add(self.XMLPageTuple(self.xml_from_file(item), True))

        for folder in parent.folders.all():
            self.get_files(folder, files)

    def xml_from_file(self, file):
        if getattr(file, 'draft_xml_page', None) is not None:
            return file.draft_xml_page

        elif getattr(file, 'xml_page', None) is not None:
            return file.xml_page

        else:
            return None

    def get(self, request):
        """
        Send all the accessible xml/html pages to the node/page MAINTAINER
        Every xmlpage is sent as:
        sp1:{
            nodes:[
                {
                    parent_node:{
                        parent_node :{
                            .
                            .
                            {
                                parent_node: <folder-name>
                                children = []
                            }
                        }
                    }
                    name: <folder-name>
                    children = []
                },

            ],
            special_leaf_nodes:[
                {
                    page: <file>,
                    status : <status>
                    id : <id>,
                    can_duplicate: <bool>
                },

            ]
        }

        """

        user_xml_pages = set()
        resp_dict = {k: {} for k in VALID_CHILDREN.keys()}
        user_special_nodes = set()

        for key in VALID_CHILDREN.keys():
            resp_dict[key]['special_leaf_nodes'] = list()
            resp_dict[key]['nodes'] = list()

        ct_xml_page = ContentType.objects.get(model='xmlpage', app_label='generator')
        ct_folder = ContentType.objects.get(model='folder')

        xml_page_perms = Permission.objects.filter(
            Q(user=request.user) & Q(role=PAGE_MAINTAINER) & Q(content_type=ct_xml_page)
        )
        folder_perms = Permission.objects.filter(
            Q(user=request.user) & Q(role=NODE_MAINTAINER) & Q(content_type=ct_folder)
        )

        # Add the XML pages on which we have NODE MAINTAINER first
        # as it is higher permission.
        for perm in folder_perms.all():
            # Permissions are generic FKs, so nothing cascades: the target may already be deleted.
            folder = perm.folders.first()
            if folder is not None:
                self.get_files(folder, user_xml_pages)

        for perm in xml_page_perms.all():
            page = perm.xml_pages.first()
            if page is not None:
                user_xml_pages.add(self.XMLPageTuple(page, False))

        for xmlpage, can_duplicate in iter(user_xml_pages):
            folder = xmlpage.get_folder
            if folder is None:
                continue
            file_dict = {
                'page': xmlpage.title,
                'status': 'draft' if xmlpage.page is None else 'publish',
                'id': xmlpage.id,
                'can_duplicate': can_duplicate,
            }
            cnt = 0
            val = []
            # Stops at the folder directly under the top-level one, or at the top-level folder itself.
            while folder.parent is not None and folder.parent.parent is not None:
                val.append(folder.folder_name)
                folder = folder.parent
                cnt += 1
            sp_name = folder.folder_name
            if sp_name not in resp_dict:
                # A page directly in a top-level folder belongs to no section.
                continue
            user_special_nodes.add(sp_name)
            if len(val) == 0:
                resp_dict[sp_name]['special_leaf_nodes'].append(file_dict)

            else:
                exists = False
                if self.searchChildNode(resp_dict[sp_name]['nodes'], val, file_dict):
                    exists = True

                if not exists:
                    resp_dict[sp_name]['nodes'].append(self.add_key(['parent_node' for x in range(cnt)], val[::-1]))
                    self.searchChildNode(resp_dict[sp_name]['nodes'], val, file_dict)

        final_dict = {}

        for item in iter(user_special_nodes):
            final_dict[item] = resp_dict[item]
        return Response(final_dict, status.HTTP_200_OK)
