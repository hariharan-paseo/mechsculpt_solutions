# -*- coding: utf-8 -*-
"""
Product APIs (all JSON, Bearer token from /api/http/login unless marked public)

PRODUCT MASTER  (product.template)                          -> full CRUD
    GET    /api/v1/products                         list (q, name, slug, status, categoryId, familyId, type,
                                                          updatedSince, needsAttention, limit/offset or page/pageSize)
    GET    /api/v1/products/<id>                    get one (with variants + their images)
    GET    /api/v1/products/by-slug/<slug>          get one by slug
    POST   /api/v1/products/create                  create (optionally with variants)
    PATCH  /api/v1/products/update/<id>             partial update (not status)
    POST   /api/v1/products/<id>/publish            draft  -> active   (runs the publish checks)
    POST   /api/v1/products/<id>/unpublish          active -> draft
    POST   /api/v1/products/<id>/archive            draft / active -> archived (final)
    POST   /api/v1/products/<id>/variants           add a variant (same as product-variants/create)
    DELETE /api/v1/products/delete/<id>             delete
    GET    /api/v1/products/<id>/image              PUBLIC image file (?size=1920|1024|512|256|128)

PRODUCT VARIANT  (product.product)                          -> full CRUD
    GET    /api/v1/product-variants                 list (productId, sku, q, includeArchived, limit, offset)
    GET    /api/v1/product-variants/<id>            get one (with multi images as URLs)
    POST   /api/v1/product-variants/create          add a variant to a product
    PATCH  /api/v1/product-variants/update/<id>     partial update (sku, barcode, prices, image)
    PATCH  /api/v1/product-variants/update-selling-price/<id>
                                                    set / clear the selling price with a current-value check
    DELETE /api/v1/product-variants/delete/<id>     delete (archived when still used)
    GET    /api/v1/product-variants/<id>/image      PUBLIC image file (?size=1920|1024|512|256|128)

PRODUCT MULTI IMAGE  (product.multi.image)                  -> read only
    GET    /api/v1/product-images                   list (productId, variantId, imageType, limit, offset)
    GET    /api/v1/product-images/<id>              get one
    GET    /api/v1/product-images/<id>/image        PUBLIC image file (fivetwo_aassi_multi_image module)

Prices are GST inclusive INR in paise (12900 = Rs 129.00). Images are sent as base64
(optionally a data: URI) and always returned as URLs.
"""
import base64
import binascii
import datetime
import logging
import re

from odoo import http
from odoo.http import request

from ..JwtRequest import jwt_request
from .api_http import (
    ApiError, _json, _org_error_response, _read_json_body, _token_user, _clean, _to_id,
    _val, _parse_paging, _require_model, AccessError, UserError, ValidationError, IntegrityError,
)

_logger = logging.getLogger(__name__)

PRODUCT_WRITABLE = {'name', 'slug', 'status', 'categoryId', 'categoryIds', 'hsnCode', 'taxClassId', 'type',
                    'isStorable', 'saleOk', 'purchaseOk', 'image', 'imageAlt', 'variants'}
PRODUCT_READONLY = {'id', 'imageUrl', 'media', 'categoryName', 'familyId', 'familyName', 'taxClassification',
                    'attributes', 'variantCount'}
VARIANT_FIELDS = {'sku', 'barcode', 'mrpPaise', 'sellingPricePaise', 'attributeValues', 'image'}
VARIANT_READONLY = {'id', 'productName', 'name', 'imageUrl', 'images', 'media', 'active'}

STATUSES = ('draft', 'active', 'archived')
SLUG_RE = re.compile(r'^[a-z0-9]+(-[a-z0-9]+)*$')
HSN_RE = re.compile(r'^\d{4,8}$')
IMAGE_SIZES = {'1920', '1024', '512', '256', '128'}
MAX_IMAGE_BYTES = 10 * 1024 * 1024
DEFAULT_LIMIT = 100
# transition -> (allowed current statuses, new status)
TRANSITIONS = {
    'publish': (('draft',), 'active'),
    'unpublish': (('active',), 'draft'),
    'archive': (('draft', 'active'), 'archived'),
}


# ===========================================================================
# Small helpers
# ===========================================================================
def _require_products():
    _require_model('product.template', 'Inventory / Product')
    if ('tax_class_code' not in request.env['product.template']._fields
            or 'selling_price' not in request.env['product.product']._fields):
        raise ApiError(500, 'SERVER_ERROR',
                       'Fields slug / catalog_status / tax_class_code / image_alt / mrp_price / selling_price '
                       'are missing: '
                       'install or upgrade the fivetwo_aassi_connector module')


def _require_multi_image():
    _require_model('product.multi.image', 'Aassi Product Multi Image')
    if 'sort_order' not in request.env['product.multi.image']._fields:
        raise ApiError(500, 'SERVER_ERROR', 'Upgrade the fivetwo_aassi_multi_image module')


def _has_multi_image():
    return 'product.multi.image' in request.env and 'sort_order' in request.env['product.multi.image']._fields


def _stamp(*dates):
    dates = [d for d in dates if d]
    return max(dates).strftime('%Y%m%d%H%M%S') if dates else ''


def _to_paise(amount):
    return int(round((amount or 0.0) * 100))


def _parse_paise(value, key, errors):
    '''Non-negative integer paise (or null = 0) -> rupees float.'''
    if value is None:
        return 0.0
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        errors[key] = 'Must be a non-negative integer in paise (e.g. 12900 = Rs 129.00) or null'
        return None
    return value / 100.0


def _parse_image(value, key, errors):
    '''base64 string (or data: URI) -> normalized base64 string; null -> False (clears the image).'''
    if value is None:
        return False
    if not isinstance(value, str) or not value.strip():
        errors[key] = 'Must be a base64 encoded image (PNG, JPEG, GIF or WebP) or null'
        return None
    data = value.strip()
    if data.startswith('data:'):
        data = data.split(',', 1)[-1]
    data = re.sub(r'\s+', '', data)
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        errors[key] = 'Not valid base64'
        return None
    if not raw:
        errors[key] = 'Image is empty'
        return None
    if len(raw) > MAX_IMAGE_BYTES:
        errors[key] = 'Image is larger than 10 MB'
        return None
    return data


def _parse_bool(body, key, errors):
    value = body.get(key)
    if not isinstance(value, bool):
        errors[key] = 'Must be true or false'
        return None
    return value


def _exact(records, field_name, value):
    '''Case-insensitive exact match (ilike alone would treat % and _ as wildcards).'''
    value = (value or '').strip().lower()
    return records.filtered(lambda r: (r[field_name] or '').strip().lower() == value)


def _paging(kw, errors):
    '''limit/offset (default 100 / 0) or page/pageSize (pageSize 1-100, default 25).'''
    if kw.get('page') not in (None, '') or kw.get('pageSize') not in (None, ''):
        page, size = kw.get('page') or '1', kw.get('pageSize') or '25'
        if not str(page).isdigit() or int(page) < 1:
            errors['page'] = 'Must be an integer >= 1'
        if not str(size).isdigit() or not 1 <= int(size) <= 100:
            errors['pageSize'] = 'Must be an integer between 1 and 100'
        if 'page' in errors or 'pageSize' in errors:
            return DEFAULT_LIMIT, 0
        return int(size), (int(page) - 1) * int(size)
    limit, offset = _parse_paging(kw, errors)
    return (limit or DEFAULT_LIMIT), (offset or 0)


def _list_response(records_data, total, limit, offset):
    return _json({
        'success': True, 'total': total, 'limit': limit, 'offset': offset,
        'page': {'page': offset // limit + 1 if limit else 1, 'pageSize': limit, 'total': total},
        'data': records_data,
    })


def _image_file_response(rec, size):
    field_name = 'image_%s' % (size if size in IMAGE_SIZES else '1920')
    if not rec or not rec.with_context(bin_size=True)[field_name]:
        return request.not_found()
    stream = request.env['ir.binary'].sudo()._get_image_stream_from(rec, field_name)
    return stream.get_response(immutable=True)


# ===========================================================================
# Serializers
# ===========================================================================
def _serialize_multi_image(img, compact=False):
    labels = dict(img._fields['image_type'].selection)
    url = img.public_url or None
    data = {
        'id': str(img.id),
        'name': img.name,
        'imageType': img.image_type,
        'imageTypeLabel': labels.get(img.image_type, img.image_type),
        'sortOrder': img.sort_order,
        'isPrimary': img.image_type == 'default',
        'imageUrl': url,
        'thumbnailUrl': (url + '&size=128') if url else None,
    }
    if not compact:
        variant = img.product_variant_id
        data.update({
            'productId': str(img.product_tmpl_id.id),
            'productName': img.product_tmpl_id.name,
            'variantId': str(variant.id) if variant else None,
            'variantName': variant.display_name if variant else None,
            'sku': (variant.default_code or None) if variant else None,
        })
    return data


def _variant_multi_images(variant):
    if not _has_multi_image() or 'multi_image_ids' not in variant._fields:
        return []
    return variant.multi_image_ids.sorted(lambda i: (i.sort_order, i.id))


def _media_item(url, alt, is_primary, sort_order):
    '''Website "Media" shape: url, alt, isPrimary, sortOrder.'''
    return {'url': url, 'alt': alt or None, 'isPrimary': bool(is_primary), 'sortOrder': sort_order}


def _variant_image_url(variant):
    # product.product.image_1920 = the variant image, else the product master image
    if not variant.with_context(bin_size=True).image_1920:
        return None
    return '%s/api/v1/product-variants/%s/image?unique=%s' % (
        variant.get_base_url(), variant.id, _stamp(variant.write_date, variant.product_tmpl_id.write_date))


def _serialize_variant(v):
    tmpl = v.product_tmpl_id
    images = _variant_multi_images(v)
    return {
        'id': str(v.id),
        'productId': str(tmpl.id),
        'productName': tmpl.name,
        'name': v.display_name,
        'sku': v.default_code or None,
        'barcode': v.barcode or None,
        'mrpPaise': _to_paise(v.mrp_price),
        'sellingPricePaise': _to_paise(v.selling_price),
        'attributeValues': {ptav.attribute_id.name: ptav.name for ptav in v.product_template_attribute_value_ids},
        'active': bool(v.active),
        'imageUrl': _variant_image_url(v),
        'images': [_serialize_multi_image(i, compact=True) for i in images],
        'media': [_media_item(i.public_url, i.name, i.image_type == 'default', i.sort_order) for i in images],
    }


def _serialize_product(t):
    categ = t.categ_id
    parent = categ.parent_id if categ else None
    family = parent if (parent and _val(parent, 'is_family', False)) else None
    hsn = _val(t, 'l10n_in_hsn_code', None) or None
    image_alt = t.image_alt or t.name
    image_url = None
    if t.with_context(bin_size=True).image_1920:
        image_url = '%s/api/v1/products/%s/image?unique=%s' % (t.get_base_url(), t.id, _stamp(t.write_date))
    variants = t.product_variant_ids  # active variants only
    return {
        'id': str(t.id),
        'name': t.name,
        'slug': t.slug or None,
        'status': t.catalog_status,
        'categoryIds': [str(categ.id)] if categ else [],
        'categoryId': str(categ.id) if categ else None,
        'categoryName': categ.name if categ else None,
        'familyId': str(family.id) if family else None,
        'familyName': family.name if family else None,
        # taxClassId is returned only together with an HSN code (website rule)
        'taxClassification': {'hsnCode': hsn, 'taxClassId': t.tax_class_code or None} if hsn else None,
        'type': t.type,
        'isStorable': bool(_val(t, 'is_storable', False)),
        'saleOk': bool(t.sale_ok),
        'purchaseOk': bool(t.purchase_ok),
        'imageUrl': image_url,
        'imageAlt': image_alt if image_url else None,
        'media': [_media_item(image_url, image_alt, True, 0)] if image_url else [],
        'attributes': [{
            'id': str(line.attribute_id.id),
            'name': line.attribute_id.name,
            'values': [{'id': str(val.id), 'value': val.name} for val in line.value_ids],
        } for line in t.attribute_line_ids],
        'variantCount': len(variants),
        'variants': [_serialize_variant(v) for v in variants],
    }


def _product_payload(t):
    return _serialize_product(t.sudo().with_context(bin_size=True))


def _variant_payload(v):
    return _serialize_variant(v.sudo().with_context(bin_size=True))


# ===========================================================================
# Lookups
# ===========================================================================
def _get_product(product_id):
    _require_products()
    rec = request.env['product.template'].sudo().browse(product_id).exists()
    if not rec:
        raise ApiError(404, 'NOT_FOUND', 'Product %s not found' % product_id)
    return rec


def _get_variant(variant_id):
    _require_products()
    rec = request.env['product.product'].sudo().browse(variant_id).exists()
    if not rec:
        raise ApiError(404, 'NOT_FOUND', 'Product variant %s not found' % variant_id)
    return rec


# ===========================================================================
# Validation
# ===========================================================================
def _parse_category(body, errors):
    if 'categoryIds' in body:
        ids = body['categoryIds']
        if not isinstance(ids, list) or len(ids) != 1:
            errors['categoryIds'] = 'Must be an array with exactly one category id (an Odoo product has one category)'
            return None
        key, raw = 'categoryIds', ids[0]
    else:
        key, raw = 'categoryId', body.get('categoryId')
    cid = _to_id(raw)
    categ = request.env['product.category'].sudo().browse(cid).exists() if cid else None
    if not categ:
        errors[key] = 'Must be the id of an existing product category'
        return None
    return categ


def _build_variant_vals(body, errors, prefix='', variant=None):
    '''Validate one variant object. Returns (vals, attribute map).'''
    is_update = variant is not None
    p = (prefix + '.') if prefix else ''
    vals, attrs = {}, {}

    if 'sku' in body or not is_update:
        sku = _clean(body.get('sku'))
        if not isinstance(sku, str) or len(sku) > 64:
            errors[p + 'sku'] = 'Required, string of 1-64 characters'
        else:
            vals['default_code'] = sku
    if 'barcode' in body:
        barcode = _clean(body.get('barcode'))
        if barcode is not None and not isinstance(barcode, str):
            errors[p + 'barcode'] = 'Must be a string or null'
        else:
            vals['barcode'] = barcode or False
    for key, field_name in (('mrpPaise', 'mrp_price'), ('sellingPricePaise', 'selling_price')):
        if key in body:
            amount = _parse_paise(body.get(key), p + key, errors)
            if amount is not None:
                vals[field_name] = amount
    if 'image' in body:
        image = _parse_image(body.get('image'), p + 'image', errors)
        if image is not None:
            vals['image_variant_1920'] = image

    if 'attributeValues' in body:
        raw = body.get('attributeValues')
        if is_update:
            errors[p + 'attributeValues'] = 'Attribute values of a saved variant cannot be changed'
        elif raw is None:
            pass
        elif not isinstance(raw, dict):
            errors[p + 'attributeValues'] = 'Must be an object like {"Pack size": "100 g"}'
        else:
            seen = set()
            for name, value in raw.items():
                name, value = _clean(name), _clean(value)
                if not isinstance(name, str) or len(name) > 100:
                    errors[p + 'attributeValues'] = 'Attribute names must be 1-100 characters'
                elif not isinstance(value, str) or len(value) > 255:
                    errors[p + 'attributeValues'] = 'Value of %r must be a string of 1-255 characters' % name
                elif name.lower() in seen:
                    errors[p + 'attributeValues'] = 'Attribute %r is given twice' % name
                else:
                    seen.add(name.lower())
                    attrs[name] = value
    return vals, attrs


def _build_product_vals(body, rec=None):
    '''Validate the product payload. Returns (template vals, parsed variants or None).'''
    is_update = rec is not None
    errors, vals = {}, {}
    Template = request.env['product.template']

    unknown = set(body) - PRODUCT_WRITABLE - PRODUCT_READONLY
    if unknown:
        errors['_unknown'] = 'Unknown field(s): %s' % ', '.join(sorted(unknown))
    if is_update:
        if 'variants' in body:
            errors['variants'] = 'Not allowed on update: use the /api/v1/product-variants APIs'
        if not (set(body) & (PRODUCT_WRITABLE - {'variants', 'status'})):
            raise ApiError(400, 'VALIDATION_ERROR', 'Provide at least one of: %s'
                           % ', '.join(sorted(PRODUCT_WRITABLE - {'variants', 'status'})))

    if 'name' in body or not is_update:
        name = _clean(body.get('name'))
        if not isinstance(name, str) or len(name) > 255:
            errors['name'] = 'Required, string of 1-255 characters'
        else:
            vals['name'] = name

    if 'slug' in body:
        slug = _clean(body.get('slug'))
        if slug is None and not is_update:
            pass  # generated from the name
        elif not isinstance(slug, str) or len(slug) > 190 or not SLUG_RE.match(slug):
            errors['slug'] = 'Lowercase letters and digits separated by single hyphens, max 190 characters'
        else:
            vals['slug'] = slug

    if 'status' in body and is_update:
        errors['status'] = ('Not allowed on update: use POST /api/v1/products/<id>/publish, '
                            '/unpublish or /archive')
    elif 'status' in body:
        if body.get('status') not in STATUSES:
            errors['status'] = 'Must be one of: %s' % ', '.join(STATUSES)
        else:
            vals['catalog_status'] = body['status']

    if 'categoryIds' in body or 'categoryId' in body:
        categ = _parse_category(body, errors)
        if categ:
            vals['categ_id'] = categ.id

    if 'hsnCode' in body:
        hsn = _clean(body.get('hsnCode'))
        if 'l10n_in_hsn_code' not in Template._fields:
            errors['hsnCode'] = 'Not supported: Indian localization (l10n_in) is not installed'
        elif hsn is not None and (not isinstance(hsn, str) or not HSN_RE.match(hsn)):
            errors['hsnCode'] = 'Must be 4-8 digits or null'
        else:
            vals['l10n_in_hsn_code'] = hsn or False

    if 'taxClassId' in body:
        tax_class = _clean(body.get('taxClassId'))
        if tax_class is not None and (not isinstance(tax_class, str) or len(tax_class) > 64):
            errors['taxClassId'] = 'Must be a string of max 64 characters or null'
        else:
            vals['tax_class_code'] = tax_class or False

    if 'imageAlt' in body:
        alt = body.get('imageAlt')
        if alt is not None and (not isinstance(alt, str) or not alt.strip() or len(alt.strip()) > 255):
            errors['imageAlt'] = 'Must be a non-empty string of max 255 characters or null'
        else:
            vals['image_alt'] = alt.strip() if alt else False

    if 'type' in body:
        allowed = Template._fields['type'].get_values(request.env)
        if body.get('type') not in allowed:
            errors['type'] = 'Must be one of: %s' % ', '.join(allowed)
        else:
            vals['type'] = body['type']

    if 'isStorable' in body:
        if 'is_storable' not in Template._fields:
            errors['isStorable'] = 'Not supported in this Odoo version'
        else:
            value = _parse_bool(body, 'isStorable', errors)
            if value is not None:
                vals['is_storable'] = value
    for key, field_name in (('saleOk', 'sale_ok'), ('purchaseOk', 'purchase_ok')):
        if key in body:
            value = _parse_bool(body, key, errors)
            if value is not None:
                vals[field_name] = value

    if 'image' in body:
        image = _parse_image(body.get('image'), 'image', errors)
        if image is not None:
            vals['image_1920'] = image

    variants = None
    if not is_update and body.get('variants') is not None:
        items = body['variants']
        if not isinstance(items, list) or not items:
            errors['variants'] = 'Must be a non-empty array'
        else:
            variants, key_sets, skus = [], set(), set()
            for i, item in enumerate(items):
                key = 'variants[%d]' % i
                if not isinstance(item, dict):
                    errors[key] = 'Must be an object'
                    continue
                bad = set(item) - VARIANT_FIELDS - VARIANT_READONLY - {'productId'}
                if bad:
                    errors[key] = 'Unknown field(s): %s' % ', '.join(sorted(bad))
                v_vals, v_attrs = _build_variant_vals(item, errors, prefix=key)
                sku = (v_vals.get('default_code') or '').lower()
                if sku and sku in skus:
                    raise ApiError(422, 'VALIDATION_ERROR', 'Duplicate SKU in the request',
                                   {key + '.sku': 'SKU %r is used twice' % v_vals['default_code']})
                skus.add(sku)
                key_sets.add(frozenset(k.lower() for k in v_attrs))
                variants.append((v_vals, v_attrs))
            if len(key_sets) > 1:
                errors['variants'] = 'Every variant must use the same attribute names in attributeValues'
            elif len(items) > 1 and key_sets == {frozenset()}:
                errors['variants'] = 'Several variants need attributeValues (e.g. {"Pack size": "100 g"})'

    if errors:
        raise ApiError(400, 'VALIDATION_ERROR', 'Invalid request body', errors)
    return vals, variants


# ===========================================================================
# Conflicts (409)
# ===========================================================================
def _check_slug_conflict(slug, exclude_id=None):
    if not slug:
        return
    domain = [('slug', '=', slug)] + ([('id', '!=', exclude_id)] if exclude_id else [])
    if request.env['product.template'].sudo().with_context(active_test=False).search_count(domain):
        raise ApiError(409, 'CONFLICT', 'Product already exists', {'slug': 'Slug %r is already used' % slug})


def _check_sku_conflict(sku, exclude_id=None):
    if not sku:
        return
    Product = request.env['product.product'].sudo().with_context(active_test=False)
    found = _exact(Product.search([('default_code', 'ilike', sku)]), 'default_code', sku)
    if exclude_id:
        found = found.filtered(lambda p: p.id != exclude_id)
    if found:
        raise ApiError(409, 'CONFLICT', 'SKU already exists',
                       {'sku': 'SKU %r is used by variant %s' % (sku, found[0].id), 'variantId': str(found[0].id)})


# ===========================================================================
# Attributes -> Odoo variants
# ===========================================================================
def _resolve_attribute(name, user):
    Attr = request.env['product.attribute']
    attr = _exact(Attr.sudo().search([('name', 'ilike', name)]), 'name', name)[:1]
    if not attr:
        attr = Attr.with_user(user).create({'name': name})
    elif attr.create_variant == 'no_variant':
        raise ApiError(422, 'VALIDATION_ERROR',
                       'Attribute %r is set to "never create variants" in Odoo' % attr.name)
    return attr.sudo()


def _resolve_value(attr, value, user):
    Value = request.env['product.attribute.value']
    val = _exact(Value.sudo().search([('attribute_id', '=', attr.id), ('name', 'ilike', value)]), 'name', value)[:1]
    if not val:
        val = Value.with_user(user).create({'attribute_id': attr.id, 'name': value})
    return val.sudo()


def _ensure_combination(tmpl, attrs, user):
    '''Add the attributes / values to the product (attribute lines) and return the
    product.template.attribute.value records of this combination.'''
    combination = request.env['product.template.attribute.value'].sudo()
    for name, value in attrs.items():
        attr = _resolve_attribute(name, user)
        val = _resolve_value(attr, value, user)
        line = tmpl.attribute_line_ids.filtered(lambda l: l.attribute_id == attr)
        if line:
            if val not in line.value_ids:
                line.with_user(user).write({'value_ids': [(4, val.id)]})
        else:
            tmpl.with_user(user).write({'attribute_line_ids': [
                (0, 0, {'attribute_id': attr.id, 'value_ids': [(6, 0, [val.id])]})]})
        tmpl.invalidate_recordset(['attribute_line_ids'])
        line = tmpl.attribute_line_ids.filtered(lambda l: l.attribute_id == attr)
        ptav = line.product_template_value_ids.filtered(lambda p: p.product_attribute_value_id == val)[:1]
        if not ptav:
            raise ApiError(500, 'SERVER_ERROR', 'Could not add %s = %s to the product' % (name, value))
        combination |= ptav
    return combination


def _find_variant(tmpl, combination):
    Product = request.env['product.product'].sudo().with_context(active_test=False)
    if not combination:
        return tmpl.with_context(active_test=False).product_variant_ids[:1]
    indices = ','.join(str(i) for i in sorted(combination.ids))
    return Product.search([('product_tmpl_id', '=', tmpl.id), ('combination_indices', '=', indices)], limit=1)


def _get_or_create_variant(tmpl, combination, user):
    variant = _find_variant(tmpl, combination)
    if not variant:
        variant = request.env['product.product'].with_user(user).create({
            'product_tmpl_id': tmpl.id,
            'product_template_attribute_value_ids': [(6, 0, combination.ids)],
        }).sudo()
    return variant


def _apply_variants_on_create(tmpl, variants, user):
    '''Create exactly the requested variants; archive any other combination Odoo generated.'''
    requested = request.env['product.product'].sudo()
    combos = [_ensure_combination(tmpl, attrs, user) for _vals, attrs in variants]
    for (v_vals, _attrs), combination in zip(variants, combos):
        variant = _get_or_create_variant(tmpl, combination, user)
        if variant in requested:
            raise ApiError(422, 'VALIDATION_ERROR', 'Two variants have the same attributeValues')
        if not variant.active:
            variant.with_user(user).write({'active': True})
        variant.with_user(user).write(v_vals)
        requested |= variant
    others = tmpl.with_context(active_test=False).product_variant_ids - requested
    others.filtered('active').with_user(user).write({'active': False})


# ===========================================================================
# Handlers - product master
# ===========================================================================
def _parse_since(value, errors):
    try:
        dt = datetime.datetime.fromisoformat(value.strip().replace('Z', '+00:00'))
    except (ValueError, AttributeError):
        errors['updatedSince'] = 'Must be an ISO date-time, e.g. 2026-11-01T00:00:00Z'
        return None
    if dt.tzinfo:
        dt = dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return dt


def _list_products(kw):
    _require_products()
    Template = request.env['product.template'].sudo()
    domain, errors = [], {}
    if kw.get('q'):
        q = kw['q'].strip()
        domain += ['|', '|', ('name', 'ilike', q), ('slug', 'ilike', q), ('product_variant_ids.default_code', 'ilike', q)]
    if kw.get('name'):
        domain.append(('name', 'ilike', kw['name']))
    if kw.get('slug'):
        domain.append(('slug', '=', kw['slug']))
    if kw.get('status'):
        if kw['status'] not in STATUSES:
            errors['status'] = 'Must be one of: %s' % ', '.join(STATUSES)
        else:
            domain.append(('catalog_status', '=', kw['status']))
    for key, field_name in (('categoryId', 'categ_id'), ('familyId', 'categ_id.parent_id')):
        if kw.get(key) not in (None, ''):
            cid = _to_id(kw[key])
            if not cid:
                errors[key] = 'Must be a number'
            else:
                domain.append((field_name, '=', cid))
    if kw.get('type'):
        domain.append(('type', '=', kw['type']))
    if kw.get('updatedSince'):
        since = _parse_since(kw['updatedSince'], errors)
        if since:
            domain.append(('write_date', '>=', since))
    needs_attention = str(kw.get('needsAttention', '')).lower() in ('1', 'true', 'yes')
    limit, offset = _paging(kw, errors)
    if errors:
        raise ApiError(400, 'VALIDATION_ERROR', 'Invalid query parameters', errors)

    if needs_attention:
        # only products that would fail the publish checks
        candidates = Template.with_context(bin_size=True).search(domain, order='id')
        failing = candidates.filtered(lambda t: _publish_problems(t))
        total = len(failing)
        records = failing[offset:offset + limit]
    else:
        total = Template.search_count(domain)
        records = Template.with_context(bin_size=True).search(domain, order='id', limit=limit, offset=offset)
    return _list_response([_serialize_product(r) for r in records], total, limit, offset)


def _create_product():
    _require_products()
    user = _token_user()
    body = _read_json_body()
    vals, variants = _build_product_vals(body)
    _check_slug_conflict(vals.get('slug'))
    for v_vals, _attrs in (variants or []):
        _check_sku_conflict(v_vals.get('default_code'))
    with request.env.cr.savepoint():
        tmpl = request.env['product.template'].with_user(user).create(vals).sudo()
        if variants:
            _apply_variants_on_create(tmpl, variants, user)
    tmpl.invalidate_recordset()
    _logger.info("create_product: id=%s by user=%s", tmpl.id, user.id)
    return _json({'success': True, 'data': _product_payload(tmpl)}, 201)


def _update_product(product_id):
    user = _token_user()
    body = _read_json_body()
    tmpl = _get_product(product_id)
    vals, _variants = _build_product_vals(body, tmpl)
    _check_slug_conflict(vals.get('slug'), tmpl.id)
    with request.env.cr.savepoint():
        tmpl.with_user(user).write(vals)
    tmpl.invalidate_recordset()
    _logger.info("update_product: id=%s by user=%s fields=%s", tmpl.id, user.id, sorted(vals))
    return _json({'success': True, 'data': _product_payload(tmpl)})


def _delete_product(product_id):
    user = _token_user()
    tmpl = _get_product(product_id)
    deleted_id = str(tmpl.id)
    try:
        with request.env.cr.savepoint():
            tmpl.with_user(user).unlink()
    except AccessError:
        raise
    except (UserError, ValidationError) + ((IntegrityError,) if IntegrityError else ()) as e:
        raise ApiError(409, 'IN_USE',
                       'Product is still used (stock, orders, ...). Use POST /api/v1/products/<id>/archive instead.',
                       {'reason': str(e)} if isinstance(e, (UserError, ValidationError)) else None)
    _logger.info("delete_product: id=%s by user=%s", deleted_id, user.id)
    return _json({'success': True, 'data': {'id': deleted_id, 'deleted': True}})


# ===========================================================================
# Handlers - product variant
# ===========================================================================
def _list_variants(kw):
    _require_products()
    Product = request.env['product.product'].sudo()
    domain, errors = [], {}
    if kw.get('productId') not in (None, ''):
        pid = _to_id(kw['productId'])
        if not pid:
            errors['productId'] = 'Must be a number'
        else:
            domain.append(('product_tmpl_id', '=', pid))
    if kw.get('sku'):
        domain.append(('default_code', 'ilike', kw['sku']))
    if kw.get('q'):
        q = kw['q'].strip()
        domain += ['|', '|', ('name', 'ilike', q), ('default_code', 'ilike', q), ('barcode', 'ilike', q)]
    if str(kw.get('includeArchived', '')).lower() in ('1', 'true', 'yes'):
        Product = Product.with_context(active_test=False)
    limit, offset = _paging(kw, errors)
    if errors:
        raise ApiError(400, 'VALIDATION_ERROR', 'Invalid query parameters', errors)

    total = Product.search_count(domain)
    records = Product.with_context(bin_size=True).search(domain, order='id', limit=limit, offset=offset)
    return _list_response([_serialize_variant(r) for r in records], total, limit, offset)


def _create_variant(product_id=None):
    '''POST /product-variants/create (productId in the body) or
    POST /products/<id>/variants (productId in the URL).'''
    _require_products()
    user = _token_user()
    body = _read_json_body()
    errors = {}
    unknown = set(body) - VARIANT_FIELDS - VARIANT_READONLY - {'productId'}
    if unknown:
        errors['_unknown'] = 'Unknown field(s): %s' % ', '.join(sorted(unknown))
    if product_id is not None:
        if 'productId' in body and _to_id(body['productId']) != product_id:
            errors['productId'] = 'Does not match the product id in the URL'
        if not request.env['product.template'].sudo().browse(product_id).exists():
            raise ApiError(404, 'NOT_FOUND', 'Product %s not found' % product_id)
    pid = product_id if product_id is not None else _to_id(body.get('productId'))
    tmpl = request.env['product.template'].sudo().browse(pid).exists() if pid else None
    if not tmpl:
        errors['productId'] = 'Required, must be the id of an existing product'
    vals, attrs = _build_variant_vals(body, errors)
    if errors:
        raise ApiError(400, 'VALIDATION_ERROR', 'Invalid request body', errors)

    lines = tmpl.attribute_line_ids.filtered(lambda l: l.attribute_id.create_variant != 'no_variant')
    product_attrs = {l.attribute_id.name.strip().lower(): l.attribute_id.name for l in lines}
    if not product_attrs:
        raise ApiError(409, 'NO_ATTRIBUTES',
                       'This product has no attributes, so it has only one variant. Update that variant instead.',
                       {'variantId': str(tmpl.product_variant_ids[:1].id) if tmpl.product_variant_ids else None})
    if {k.lower() for k in attrs} != set(product_attrs):
        raise ApiError(422, 'VALIDATION_ERROR', 'attributeValues must contain exactly these attributes: %s'
                       % ', '.join(sorted(product_attrs.values())),
                       {'attributes': sorted(product_attrs.values())})
    _check_sku_conflict(vals.get('default_code'))

    before = set(tmpl.with_context(active_test=False).product_variant_ids.ids)
    with request.env.cr.savepoint():
        combination = _ensure_combination(tmpl, attrs, user)
        variant = _find_variant(tmpl, combination)
        if variant and variant.id in before:
            if variant.active:
                raise ApiError(409, 'CONFLICT', 'A variant with these attribute values already exists',
                               {'variantId': str(variant.id)})
            variant.with_user(user).write({'active': True})  # bring back an archived combination
        variant = variant or _get_or_create_variant(tmpl, combination, user)
        variant.with_user(user).write(vals)
        # 'always' attributes make Odoo generate every new combination: keep only the requested one
        extra = tmpl.with_context(active_test=False).product_variant_ids.filtered(
            lambda p: p.id not in before and p != variant and p.active)
        extra.with_user(user).write({'active': False})
    variant.invalidate_recordset()
    _logger.info("create_variant: id=%s product=%s by user=%s", variant.id, tmpl.id, user.id)
    return _json({'success': True, 'data': _variant_payload(variant)}, 201)


def _update_variant(variant_id):
    user = _token_user()
    body = _read_json_body()
    variant = _get_variant(variant_id)
    errors = {}
    allowed = VARIANT_FIELDS | {'expectedSellingPricePaise'}
    unknown = set(body) - allowed - VARIANT_READONLY - {'productId'}
    if unknown:
        errors['_unknown'] = 'Unknown field(s): %s' % ', '.join(sorted(unknown))
    if 'productId' in body and _to_id(body['productId']) != variant.product_tmpl_id.id:
        errors['productId'] = 'A variant cannot be moved to another product'
    if not (set(body) & (VARIANT_FIELDS - {'attributeValues'})):
        raise ApiError(400, 'VALIDATION_ERROR',
                       'Provide at least one of: barcode, image, mrpPaise, sellingPricePaise, sku')
    vals, _attrs = _build_variant_vals(body, errors, variant=variant)
    if errors:
        raise ApiError(400, 'VALIDATION_ERROR', 'Invalid request body', errors)
    # Optional optimistic check, like the website API: refuse if the price changed since it was read
    if 'expectedSellingPricePaise' in body:
        expected = body['expectedSellingPricePaise'] or 0
        current = _to_paise(variant.selling_price)
        if expected != current:
            raise ApiError(409, 'CONFLICT', 'The selling price changed since it was read.',
                           {'sellingPricePaise': current})
    if vals.get('default_code'):
        _check_sku_conflict(vals['default_code'], variant.id)
    with request.env.cr.savepoint():
        variant.with_user(user).write(vals)
    variant.invalidate_recordset()
    _logger.info("update_variant: id=%s by user=%s fields=%s", variant.id, user.id, sorted(vals))
    return _json({'success': True, 'data': _variant_payload(variant)})


def _delete_variant(variant_id):
    user = _token_user()
    variant = _get_variant(variant_id)
    tmpl = variant.product_tmpl_id
    if variant.active and len(tmpl.product_variant_ids) <= 1:
        raise ApiError(409, 'LAST_VARIANT', 'This is the only variant of the product. Delete the product instead.',
                       {'productId': str(tmpl.id)})
    deleted_id = str(variant.id)
    with request.env.cr.savepoint():
        target = variant.with_user(user)
        if hasattr(target, '_unlink_or_archive'):
            target._unlink_or_archive()  # Odoo: delete, or archive when still referenced
        else:
            try:
                with request.env.cr.savepoint():
                    target.unlink()
            except Exception:
                target.write({'active': False})
    deleted = not variant.exists()
    _logger.info("delete_variant: id=%s by user=%s deleted=%s", deleted_id, user.id, deleted)
    return _json({'success': True, 'data': {'id': deleted_id, 'deleted': deleted, 'archived': not deleted}})


def _update_selling_price(variant_id):
    '''Website "Update variant selling price": both fields required, null clears (stored as 0).'''
    user = _token_user()
    body = _read_json_body()
    variant = _get_variant(variant_id)
    errors = {}
    unknown = set(body) - {'sellingPricePaise', 'expectedSellingPricePaise'}
    if unknown:
        errors['_unknown'] = 'Unknown field(s): %s' % ', '.join(sorted(unknown))
    for key in ('sellingPricePaise', 'expectedSellingPricePaise'):
        if key not in body:
            errors[key] = 'Required (integer paise or null)'
    price = _parse_paise(body.get('sellingPricePaise'), 'sellingPricePaise', errors)
    expected = _parse_paise(body.get('expectedSellingPricePaise'), 'expectedSellingPricePaise', errors)
    if errors:
        raise ApiError(400, 'VALIDATION_ERROR', 'Invalid request body', errors)
    current = _to_paise(variant.selling_price)
    if _to_paise(expected) != current:
        raise ApiError(409, 'CONFLICT', 'The selling price changed since it was read.',
                       {'sellingPricePaise': current})
    with request.env.cr.savepoint():
        variant.with_user(user).write({'selling_price': price})
    variant.invalidate_recordset()
    _logger.info("update_selling_price: variant=%s %s -> %s by user=%s",
                 variant.id, current, _to_paise(price), user.id)
    return _json({'success': True, 'data': _variant_payload(variant)})


def _publish_problems(t):
    '''Unmet publish requirements of a product (empty list = can be published).'''
    problems = []
    if not (t.name or '').strip():
        problems.append('name is empty')
    if not t.slug:
        problems.append('slug is empty')
    if not t.categ_id:
        problems.append('a category is required')
    variants = t.product_variant_ids
    if not variants:
        problems.append('at least one active variant is required')
    no_sku = variants.filtered(lambda v: not (v.default_code or '').strip())
    if no_sku:
        problems.append('every variant needs a SKU (missing on variant %s)' % ', '.join(str(i) for i in no_sku.ids))
    if 'l10n_in_hsn_code' not in t._fields:
        problems.append('HSN code is required (Indian localization l10n_in is not installed)')
    elif not t.l10n_in_hsn_code:
        problems.append('HSN code is required')
    if not t.with_context(bin_size=True).image_1920:
        problems.append('a primary product image is required')
    return problems


def _change_status(product_id, transition):
    user = _token_user()
    tmpl = _get_product(product_id)
    allowed_from, new_status = TRANSITIONS[transition]
    if tmpl.catalog_status not in allowed_from:
        raise ApiError(409, 'CONFLICT', 'Cannot %s a product with status %r' % (transition, tmpl.catalog_status),
                       {'status': tmpl.catalog_status, 'allowedFrom': list(allowed_from)})
    if transition == 'publish':
        problems = _publish_problems(tmpl)
        if problems:
            raise ApiError(422, 'VALIDATION_ERROR', 'Publish checks failed: %s' % '; '.join(problems),
                           {'requirements': problems})
    with request.env.cr.savepoint():
        tmpl.with_user(user).write({'catalog_status': new_status})
    tmpl.invalidate_recordset()
    _logger.info("%s_product: id=%s by user=%s", transition, tmpl.id, user.id)
    return _json({'success': True, 'data': _product_payload(tmpl)})


# ===========================================================================
# Handlers - product multi image (read only)
# ===========================================================================
def _list_multi_images(kw):
    _require_multi_image()
    Image = request.env['product.multi.image'].sudo()
    domain, errors = [], {}
    for key, field_name in (('productId', 'product_tmpl_id'), ('variantId', 'product_variant_id')):
        if kw.get(key) not in (None, ''):
            rid = _to_id(kw[key])
            if not rid:
                errors[key] = 'Must be a number'
            else:
                domain.append((field_name, '=', rid))
    if kw.get('imageType'):
        image_type = kw['imageType'].strip().lower().replace('-', '_')  # accepts sort-1 and sort_1
        allowed = [k for k, _l in Image._fields['image_type'].selection]
        if image_type not in allowed:
            errors['imageType'] = 'Must be one of: %s' % ', '.join(allowed)
        else:
            domain.append(('image_type', '=', image_type))
    limit, offset = _paging(kw, errors)
    if errors:
        raise ApiError(400, 'VALIDATION_ERROR', 'Invalid query parameters', errors)

    total = Image.search_count(domain)
    records = Image.with_context(bin_size=True).search(domain, limit=limit, offset=offset)
    return _list_response([_serialize_multi_image(r) for r in records], total, limit, offset)


def _get_multi_image(image_id):
    _require_multi_image()
    rec = request.env['product.multi.image'].sudo().with_context(bin_size=True).browse(image_id).exists()
    if not rec:
        raise ApiError(404, 'NOT_FOUND', 'Product image %s not found' % image_id)
    return _json({'success': True, 'data': _serialize_multi_image(rec)})


# ===========================================================================
# Routes
# ===========================================================================
class ProductApiController(http.Controller):

    # ----------------------------- product master -----------------------------
    @http.route('/api/v1/products', type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    @jwt_request.middlewares('jwt')
    def list_products(self, **kw):
        try:
            return _list_products(kw)
        except Exception as e:
            return _org_error_response(e, 'list_products')

    @http.route('/api/v1/products/<int:product_id>', type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    @jwt_request.middlewares('jwt')
    def get_product(self, product_id, **kw):
        try:
            return _json({'success': True, 'data': _product_payload(_get_product(product_id))})
        except Exception as e:
            return _org_error_response(e, 'get_product')

    @http.route('/api/v1/products/by-slug/<string:slug>', type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    @jwt_request.middlewares('jwt')
    def get_product_by_slug(self, slug, **kw):
        try:
            _require_products()
            rec = request.env['product.template'].sudo().with_context(active_test=False).search(
                [('slug', '=', slug)], limit=1)
            if not rec:
                raise ApiError(404, 'NOT_FOUND', 'Product with slug %r not found' % slug)
            return _json({'success': True, 'data': _product_payload(rec)})
        except Exception as e:
            return _org_error_response(e, 'get_product_by_slug')

    @http.route('/api/v1/products/create', type='http', auth='public', methods=['POST'], csrf=False, cors='*')
    @jwt_request.middlewares('jwt')
    def create_product(self, **kw):
        try:
            return _create_product()
        except Exception as e:
            return _org_error_response(e, 'create_product')

    @http.route('/api/v1/products/update/<int:product_id>', type='http', auth='public', methods=['PATCH'], csrf=False, cors='*')
    @jwt_request.middlewares('jwt')
    def update_product(self, product_id, **kw):
        try:
            return _update_product(product_id)
        except Exception as e:
            return _org_error_response(e, 'update_product')

    # Change product status: publish (draft -> active), unpublish (active -> draft), archive (-> archived, final)
    @http.route('/api/v1/products/<int:product_id>/<any(publish,unpublish,archive):transition>', type='http',
                auth='public', methods=['POST'], csrf=False, cors='*')
    @jwt_request.middlewares('jwt')
    def change_product_status(self, product_id, transition, **kw):
        try:
            return _change_status(product_id, transition)
        except Exception as e:
            return _org_error_response(e, 'change_product_status')

    # Add variant (website path style); same as POST /api/v1/product-variants/create
    @http.route('/api/v1/products/<int:product_id>/variants', type='http', auth='public', methods=['POST'], csrf=False, cors='*')
    @jwt_request.middlewares('jwt')
    def add_product_variant(self, product_id, **kw):
        try:
            return _create_variant(product_id)
        except Exception as e:
            return _org_error_response(e, 'add_product_variant')

    @http.route('/api/v1/products/delete/<int:product_id>', type='http', auth='public', methods=['DELETE'], csrf=False, cors='*')
    @jwt_request.middlewares('jwt')
    def delete_product(self, product_id, **kw):
        try:
            return _delete_product(product_id)
        except Exception as e:
            return _org_error_response(e, 'delete_product')

    # Public (no token) so imageUrl works in <img src="...">
    @http.route('/api/v1/products/<int:product_id>/image', type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    def product_image(self, product_id, size=None, **kw):
        if 'product.template' not in request.env:
            return request.not_found()
        return _image_file_response(request.env['product.template'].sudo().browse(product_id).exists(), size)

    # ----------------------------- product variant ----------------------------
    @http.route('/api/v1/product-variants', type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    @jwt_request.middlewares('jwt')
    def list_product_variants(self, **kw):
        try:
            return _list_variants(kw)
        except Exception as e:
            return _org_error_response(e, 'list_product_variants')

    @http.route('/api/v1/product-variants/<int:variant_id>', type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    @jwt_request.middlewares('jwt')
    def get_product_variant(self, variant_id, **kw):
        try:
            return _json({'success': True, 'data': _variant_payload(_get_variant(variant_id))})
        except Exception as e:
            return _org_error_response(e, 'get_product_variant')

    @http.route('/api/v1/product-variants/create', type='http', auth='public', methods=['POST'], csrf=False, cors='*')
    @jwt_request.middlewares('jwt')
    def create_product_variant(self, **kw):
        try:
            return _create_variant()
        except Exception as e:
            return _org_error_response(e, 'create_product_variant')

    @http.route('/api/v1/product-variants/update/<int:variant_id>', type='http', auth='public', methods=['PATCH'], csrf=False, cors='*')
    @jwt_request.middlewares('jwt')
    def update_product_variant(self, variant_id, **kw):
        try:
            return _update_variant(variant_id)
        except Exception as e:
            return _org_error_response(e, 'update_product_variant')

    @http.route('/api/v1/product-variants/update-selling-price/<int:variant_id>', type='http', auth='public', methods=['PATCH'], csrf=False, cors='*')
    @jwt_request.middlewares('jwt')
    def update_variant_selling_price(self, variant_id, **kw):
        try:
            return _update_selling_price(variant_id)
        except Exception as e:
            return _org_error_response(e, 'update_variant_selling_price')

    @http.route('/api/v1/product-variants/delete/<int:variant_id>', type='http', auth='public', methods=['DELETE'], csrf=False, cors='*')
    @jwt_request.middlewares('jwt')
    def delete_product_variant(self, variant_id, **kw):
        try:
            return _delete_variant(variant_id)
        except Exception as e:
            return _org_error_response(e, 'delete_product_variant')

    # Public (no token) so imageUrl works in <img src="...">
    @http.route('/api/v1/product-variants/<int:variant_id>/image', type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    def product_variant_image(self, variant_id, size=None, **kw):
        if 'product.product' not in request.env:
            return request.not_found()
        return _image_file_response(request.env['product.product'].sudo().browse(variant_id).exists(), size)

    # ----------------------------- product multi image ------------------------
    @http.route('/api/v1/product-images', type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    @jwt_request.middlewares('jwt')
    def list_product_images(self, **kw):
        try:
            return _list_multi_images(kw)
        except Exception as e:
            return _org_error_response(e, 'list_product_images')

    @http.route('/api/v1/product-images/<int:image_id>', type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    @jwt_request.middlewares('jwt')
    def get_product_image(self, image_id, **kw):
        try:
            return _get_multi_image(image_id)
        except Exception as e:
            return _org_error_response(e, 'get_product_image')
