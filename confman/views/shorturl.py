from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.template.loader import render_to_string
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.viewsets import ModelViewSet

from chakra_auth.permissions.is_conf_admin import IsConfAdmin
from chakra_auth.throttles import LimitBeforePermissionMixin
from chakra_backend.settings import CONFMAN_BASE_URL
from confman.constants import *
from confman.models import Shorturl
from confman.models.subdomain import Subdomain
from confman.permissions.shorturl import MaintainsShorturlTarget
from confman.serializers import ShortUrlCreateOrUpdateSerializer, ShortUrlRetrieveSerializer
from confman.signals.short_url import create_shorturl_configuration, is_valid_short_url
from confman.utils import _send_mail
from generator.permissions.publish import FacultyProfilePermission
from generator.utils.get_faculty_details import get_faculty_details

ChakraUser = apps.get_model('chakra_auth', 'ChakraUser')


INVALID_SHORTURL_RESPONSE = {
    'shorturl': ['Only letters, digits, hyphens, underscores, dots, tildes and forward slashes are allowed.']
}


class ShorturlViewSet(ModelViewSet):
    serializer_class = ShortUrlRetrieveSerializer
    permission_classes_by_action = {
        'default': [IsAuthenticated],
        'list': [IsConfAdmin],
        'retrieve': [IsConfAdmin],
        'create': [MaintainsShorturlTarget],
        'update': [MaintainsShorturlTarget],
        'partial_update': [MaintainsShorturlTarget],
        # The editor offers delete to a page's maintainers; conf admins keep it too.
        'destroy': [IsConfAdmin | MaintainsShorturlTarget],
    }
    recipients = ChakraUser.objects.filter(is_conf_admin=True)

    def get_queryset(self):
        # Only the list is of requests waiting for an answer: one short URL is found whatever its status.
        if self.action == 'list':
            return Shorturl.objects.filter(approval_status=PENDING_STATUS)
        return Shorturl.objects.all()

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
        if self.action == 'create' or self.action == 'update':
            return ShortUrlCreateOrUpdateSerializer
        return ShortUrlRetrieveSerializer

    def generate_email_template(self, file, instance):
        message = render_to_string(
            f'email/shorturl/{file}.html',
            {
                'shorturl': instance,
                'page_link': instance.content_object.link,
                'conf_url': f'{CONFMAN_BASE_URL}/shorturls',
            },
        )
        return message

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        data = serializer.validated_data
        obj = data.get('content_object')
        self.check_object_permissions(self.request, obj)

        data = {**data}
        qs_subdomains = set(data.get('subdomains'))
        data.pop('subdomains')
        shorturl = Shorturl.objects.create(**data)
        shorturl.subdomains.add(*qs_subdomains)
        shorturl.save()
        recipients = list(self.get_recipients())
        subject = SHORTURL_REQUEST_SUBJECT.format(page_link=shorturl.content_object.link)
        email_message = self.generate_email_template(file='request', instance=shorturl)
        _send_mail.delay(subject=subject, template=email_message, recipients=recipients)

        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)

    def partial_update(self, request, *args, **kwargs):
        try:
            shorturl_obj = Shorturl.objects.get(pk=kwargs['pk'])
        except (Shorturl.DoesNotExist, ValueError):
            raise NotFound('Invalid primary key for Shorturl') from None
        shorturl = request.data.get('shorturl', None)

        if shorturl is None or shorturl == shorturl_obj.shorturl:
            return super().partial_update(request, *args, **kwargs)
        # One transaction, so a failure below leaves the approval status as it was.
        with transaction.atomic():
            shorturl_obj.approval_status = PENDING_STATUS
            shorturl_obj.save()
            response = super().partial_update(request, *args, **kwargs)
            shorturl_obj.refresh_from_db()
            recipients = list(self.get_recipients())
            subject = SHORTURL_REQUEST_SUBJECT.format(page_link=shorturl_obj.content_object.link)
            email_message = self.generate_email_template(file='request', instance=shorturl_obj)
            _send_mail.delay(subject=subject, template=email_message, recipients=recipients)
        return response

    @action(detail=True, methods=['get'], permission_classes=[IsConfAdmin])
    def approve(self, request, pk=None):
        # Approve request
        shortUrlInstance = Shorturl.objects.get(pk=pk)
        shortUrlInstance.approval_status = APPROVED_STATUS
        shortUrlInstance.save(update_fields=['approval_status'])
        if shortUrlInstance.requesting_person:
            self.recipients |= ChakraUser.objects.filter(id=shortUrlInstance.requesting_person.id)
        recipients = list(self.get_recipients())
        subject = SHORTURL_APPROVAL_SUBJECT.format(page_link=shortUrlInstance.content_object.link)
        email_message = self.generate_email_template(file='approve', instance=shortUrlInstance)
        _send_mail.delay(subject=subject, template=email_message, recipients=recipients)
        return Response({'status': 'Request Approved'}, status=status.HTTP_200_OK)

    @action(detail=True, methods=['get', 'post'], permission_classes=[IsConfAdmin])
    def reject(self, request, pk=None):
        # Reject request
        shortUrlInstance = Shorturl.objects.get(pk=pk)
        was_approved = shortUrlInstance.approval_status == APPROVED_STATUS
        shortUrlInstance.approval_status = DECLINED_STATUS
        shortUrlInstance.rejection_reason = request.data['rejection_reason']
        shortUrlInstance.save(update_fields=['approval_status', 'rejection_reason'])
        # The save signal only regenerates on approval, so a revoked short url would stay in the config.
        if was_approved and shortUrlInstance.url_type == FACULTY_SHORT_URL:
            create_shorturl_configuration.delay()
        if shortUrlInstance.requesting_person:
            self.recipients |= ChakraUser.objects.filter(id=shortUrlInstance.requesting_person.id)
        recipients = list(self.get_recipients())
        subject = SHORTURL_REJECT_SUBJECT.format(page_link=shortUrlInstance.content_object.link)
        email_message = self.generate_email_template(file='reject', instance=shortUrlInstance)
        _send_mail.delay(subject=subject, template=email_message, recipients=recipients)
        return Response({'status': 'Request Rejected'}, status=status.HTTP_200_OK)


class ShortURLFacultyProfile(LimitBeforePermissionMixin, APIView):
    """
    This APIView is for fac_app and chakra interaction to create Short Url from faculty-profile
    """

    recipients = ChakraUser.objects.filter(is_conf_admin=True)

    def get_recipients(self):
        return self.recipients.values_list('email', flat=True).distinct()

    def generate_email_template(self, file, instance):
        message = render_to_string(
            f'email/shorturl/{file}.html',
            {
                'shorturl': instance,
                'page_link': instance.content_object.link,
                'conf_url': f'{CONFMAN_BASE_URL}/shorturls',
            },
        )
        return message

    permission_classes = [FacultyProfilePermission]
    throttle_scope = 'shared_token'

    def get(self, request, format=None):
        return Response({'msg': 'Chakra integrated'}, status=status.HTTP_200_OK)

    def post(self, request):
        emp_id = request.data.get('employee_id', None)
        dept = request.data.get('dept', None)
        (fac_prof_xml, _, error, response) = get_faculty_details(dept=dept, emp_id=emp_id, exclude_draft=True)
        if error:
            return response
        shorturls = fac_prof_xml.shorturl.all()
        action = request.data.get('action', None)

        if action == 'get':
            try:
                shorturls = fac_prof_xml.shorturl.all()
                serializer = ShortUrlRetrieveSerializer(shorturls, many=True)
                return Response(serializer.data, status=status.HTTP_200_OK)
            except Exception:
                return Response(status=status.HTTP_400_BAD_REQUEST, data='Something went wrong. Try again')

        if action == 'post':
            short = request.data.get('short', None)
            if short is None:
                return Response({'msg': 'shorturl not provided'}, status=status.HTTP_400_BAD_REQUEST)
            if not is_valid_short_url(short):
                return Response(INVALID_SHORTURL_RESPONSE, status=status.HTTP_400_BAD_REQUEST)
            subdomains = Subdomain.objects.filter(
                Q(folder__folder_name=dept) | Q(shortname=IITR_SHORTNAME)
            ).values_list('id', flat=True)
            qs_subdomains = set(subdomains)

            try:
                shorturl = Shorturl.objects.create(
                    shorturl=short,
                    url_type=FACULTY_SHORT_URL,
                    object_id=fac_prof_xml.id,
                    approval_status=PENDING_STATUS,
                    content_object=fac_prof_xml,
                )
                shorturl.subdomains.add(*qs_subdomains)
                shorturl.save()
                recipients = list(self.get_recipients())
                subject = SHORTURL_REQUEST_SUBJECT.format(page_link=shorturl.content_object.link)
                email_message = self.generate_email_template(file='request', instance=shorturl)
                _send_mail.delay(subject=subject, template=email_message, recipients=recipients)
                return Response(ShortUrlRetrieveSerializer(shorturl).data, status=status.HTTP_201_CREATED)

            except Exception as e:
                return Response(status=status.HTTP_400_BAD_REQUEST, data=e.args)

        if action == 'put':
            pk = request.data.get('id', None)
            try:
                shorturl_obj = Shorturl.objects.get(pk=pk)
            except Shorturl.DoesNotExist:
                raise ValidationError('Invalid primary key for Shorturl')

            shorturl = request.data.get('short', None)
            prev_approval_status = shorturl_obj.approval_status
            if not is_valid_short_url(shorturl):
                return Response(INVALID_SHORTURL_RESPONSE, status=status.HTTP_400_BAD_REQUEST)
            try:
                shorturl_obj.approval_status = PENDING_STATUS
                shorturl_obj.shorturl = shorturl
                shorturl_obj.save()
                recipients = list(self.get_recipients())
                subject = SHORTURL_REQUEST_SUBJECT.format(page_link=shorturl_obj.content_object.link)
                email_message = self.generate_email_template(file='request', instance=shorturl_obj)
                _send_mail.delay(subject=subject, template=email_message, recipients=recipients)
                serializer = ShortUrlRetrieveSerializer(shorturl_obj)
                return Response(serializer.data, status=status.HTTP_201_CREATED)
            except ValidationError as e:
                shorturl_obj.approval_status = prev_approval_status
                shorturl_obj.save()
                raise e

        if action == 'delete':
            pk = request.data.get('id', None)
            type(pk)
            try:
                shorturl_obj = Shorturl.objects.get(pk=pk)
            except Shorturl.DoesNotExist:
                raise ValidationError('Invalid primary key for Shorturl')

            try:
                shorturl_obj.delete()
            except Exception:
                return Response({'msg': 'Deletion failed'}, status=status.HTTP_400_BAD_REQUEST)

            return Response({'msg': 'Deleted successfully'}, status=status.HTTP_200_OK)

        return Response({'msg': 'Action not supported'}, status=status.HTTP_400_BAD_REQUEST)
