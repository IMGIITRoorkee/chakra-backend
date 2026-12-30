from django.apps import apps
from django.db import transaction
from django.db.models import Q
from django.template.loader import render_to_string
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.viewsets import ModelViewSet

from chakra_auth.permissions import IsConfAdmin
from chakra_backend.settings import CONFMAN_BASE_URL
from confman.constants import *
from confman.models import Subdomain
from confman.serializers import SubdomainCreateOrUpdateSerializer, SubdomainRetrieveSerializer
from confman.signals.subdomain import ConfigNotWritten, delete_configuration_util
from confman.utils import _send_mail
from filemanager.models.folder import Folder
from filemanager.permissions.folder import HasFolderOwnerPermission
from generator.models import XMLPage
from generator.serializers import XMLPageSerializer

ChakraUser = apps.get_model('chakra_auth', 'ChakraUser')


class SubdomainViewset(ModelViewSet):
    serializer_class = SubdomainRetrieveSerializer
    queryset = Subdomain.objects.all().select_related('folder')
    permission_classes_by_action = {
        'default': [IsAuthenticated],
        'list': [IsConfAdmin],
        'retrieve': [IsConfAdmin],
        'create': [HasFolderOwnerPermission],
        'update': [HasFolderOwnerPermission],
        'partial_update': [HasFolderOwnerPermission],
        'destroy': [IsConfAdmin],
    }

    recipients = ChakraUser.objects.filter(is_conf_admin=True)

    def get_recipients(self):
        recipients = self.recipients

        if self.request.user.is_authenticated:
            self.recipients = recipients.filter(~Q(id=self.request.user.id))

        return self.recipients.values_list('email', flat=True).distinct()

    def get_permissions(self):
        try:
            return [permission() for permission in self.permission_classes_by_action[self.action]]
        except KeyError:
            permission_classes = self.permission_classes or self.permission_classes_by_action['default']
            return [permission() for permission in permission_classes]

    def get_serializer_class(self):
        if self.action in ('create', 'update', 'partial_update'):
            return SubdomainCreateOrUpdateSerializer
        return SubdomainRetrieveSerializer

    def handle_exception(self, exc):
        # Raised by a save of an approved subdomain, inside a transaction, so the row is as it was.
        if isinstance(exc, ConfigNotWritten):
            error = f'{exc} Nothing was changed.'
            return Response({'error': error}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        return super().handle_exception(exc)

    def generate_email_template(self, file, instance):
        message = render_to_string(
            f'email/subdomain/{file}.html', {'subdomain': instance, 'conf_url': f'{CONFMAN_BASE_URL}/subdomain'}
        )
        return message

    def perform_create(self, serializer):
        data = serializer.validated_data
        self.check_object_permissions(self.request, data.get('folder'))
        subdomainInstance = serializer.save()
        recipients = list(self.get_recipients())
        subject = SUBDOMAIN_REQUEST_SUBJECT.format(folder_name=subdomainInstance.folder.folder_name)
        email_message = self.generate_email_template(file='request', instance=subdomainInstance)
        _send_mail.delay(subject=subject, template=email_message, recipients=recipients)

    def perform_update(self, serializer):
        subdomainInstance = self.get_object()
        self.check_object_permissions(self.request, subdomainInstance.folder)
        with transaction.atomic():
            serializer.save()
        recipients = list(self.get_recipients())
        subject = SUBDOMAIN_REQUEST_SUBJECT.format(folder_name=subdomainInstance.folder.folder_name)
        email_message = self.generate_email_template(file='request', instance=subdomainInstance)
        _send_mail.delay(subject=subject, template=email_message, recipients=recipients)

    @action(detail=True, methods=['get'], permission_classes=[IsConfAdmin])
    def approve(self, request, pk=None):
        # Approve request
        subdomainInstance = Subdomain.objects.get(pk=pk)
        subdomainInstance.approval_status = APPROVED_STATUS
        # Saving writes the config. If that fails the request stays as it was, and nobody is mailed.
        with transaction.atomic():
            subdomainInstance.save(update_fields=['approval_status'])
        if subdomainInstance.requesting_person:
            self.recipients |= ChakraUser.objects.filter(id=subdomainInstance.requesting_person.id)
        recipients = list(self.get_recipients())
        subject = SUDBOMAIN_APPROVAL_SUBJECT.format(folder_name=subdomainInstance.folder.folder_name)
        email_message = self.generate_email_template(file='approve', instance=subdomainInstance)
        _send_mail.delay(subject=subject, template=email_message, recipients=recipients)
        return Response({'status': 'Request Approved'}, status=status.HTTP_200_OK)

    @action(detail=True, methods=['get', 'post'], permission_classes=[IsConfAdmin])
    def reject(self, request, pk=None):
        # Reject request
        subdomainInstance = Subdomain.objects.get(pk=pk)
        was_approved = subdomainInstance.approval_status == APPROVED_STATUS
        subdomainInstance.approval_status = DECLINED_STATUS
        subdomainInstance.rejection_reason = request.data['rejection_reason']
        subdomainInstance.save(update_fields=['approval_status', 'rejection_reason'])
        # Config is only written on approval, so revoking must remove it or the subdomain stays served.
        if was_approved:
            delete_configuration_util(subdomainInstance)

        if subdomainInstance.requesting_person:
            self.recipients |= ChakraUser.objects.filter(id=subdomainInstance.requesting_person.id)
        recipients = list(self.get_recipients())
        subject = SUBDOMAIN_REJECTION_SUBJECT.format(folder_name=subdomainInstance.folder.folder_name)
        email_message = self.generate_email_template(file='reject', instance=subdomainInstance)

        _send_mail.delay(subject=subject, template=email_message, recipients=recipients)

        return Response({'status': 'Request Rejected'}, status=status.HTTP_200_OK)

    def fetch_folder_subdomains(self, folder):
        qs = Subdomain.objects.none()
        while folder.parent is not None:
            qs |= folder.subdomains.all()
            folder = folder.parent
        qs |= folder.subdomains.all()
        qs = qs.distinct()
        qs = qs.filter(approval_status=APPROVED_STATUS)
        return qs

    @staticmethod
    def maintains(user, folder_or_page):
        """Whether the user is a chakra admin or has a permission on this folder or page."""
        # `maintainers` holds Permission rows, so it is asked by user, not searched for one.
        return user.is_chakra_admin or folder_or_page.maintainers.filter(user=user).exists()

    @action(detail=True, methods=['get'], permission_classes=[IsAuthenticated])
    def get_folder_subdomains(self, request, pk=None):
        try:
            folder = Folder.objects.get(pk=pk)
        except Folder.DoesNotExist:
            return Response({'error': 'Folder does not exist for this id'}, status=status.HTTP_404_NOT_FOUND)
        if not self.maintains(request.user, folder):
            return Response({'error': 'User requesting is not a maintainer'}, status=status.HTTP_403_FORBIDDEN)
        return Response(
            {'subdomains': SubdomainRetrieveSerializer(self.fetch_folder_subdomains(folder), many=True).data}
        )

    @action(detail=True, methods=['get'], permission_classes=[IsAuthenticated])
    def get_page_subdomains(self, request, pk=None):
        try:
            xml_page = XMLPage.objects.get(pk=pk)
        except XMLPage.DoesNotExist:
            return Response({'error': 'Page does not exist for this id'}, status=status.HTTP_404_NOT_FOUND)

        if not self.maintains(request.user, xml_page):
            return Response({'error': 'Requesting user must be a maintainer'}, status=status.HTTP_403_FORBIDDEN)
        folder = xml_page.get_folder
        return Response(
            {'subdomains': SubdomainRetrieveSerializer(self.fetch_folder_subdomains(folder), many=True).data}
        )

    @action(detail=True, methods=['get'], permission_classes=[HasFolderOwnerPermission])
    def get_homepages(self, request, pk=None):
        try:
            folder = Folder.objects.get(pk=str(pk))
        except Folder.DoesNotExist:
            return Response({'error': 'Folder does not exist for this id'}, status=status.HTTP_404_NOT_FOUND)
        files = folder.files.filter(Q(xml_page__isnull=False))
        xml_pages = XMLPage.objects.filter(file__in=files)
        return Response({'pages': XMLPageSerializer(xml_pages, many=True).data}, status=status.HTTP_200_OK)
