# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Read native invoice payment forms without exposing credentials or buying anything."""
from telethon import functions, types

from .config import TelyxError
from .bot_api import redact_json
from .message_content import redact_projected_links
from .native_routing import message_route


def safe_form_result(value):
    return redact_json(redact_projected_links(value, scan_text_urls=True))


def invoice_media(media):
    if not isinstance(media,types.MessageMediaInvoice):
        raise TelyxError("native_invoice_message_required")
    if (not isinstance(media.title,str) or not isinstance(media.description,str)
            or not isinstance(media.currency,str) or type(media.total_amount) is not int):
        raise TelyxError("native_invoice_unconfirmed")
    result={"title":media.title,"description":media.description,"currency":media.currency,
            "total_amount":media.total_amount,"test":bool(media.test)}
    if media.receipt_msg_id is not None:
        if type(media.receipt_msg_id) is not int or media.receipt_msg_id<=0:
            raise TelyxError("native_invoice_receipt_identity_unconfirmed")
        result["receipt_message_id"]=media.receipt_msg_id
    return result


def form_invoice(invoice):
    if (not isinstance(invoice,types.Invoice) or not isinstance(invoice.currency,str)
            or not isinstance(invoice.prices,list)
            or not invoice.prices):
        raise TelyxError("native_payment_form_unconfirmed")
    prices=[]
    for item in invoice.prices:
        if (not isinstance(item,types.LabeledPrice) or not isinstance(item.label,str)
                or type(item.amount) is not int):
            raise TelyxError("native_payment_form_unconfirmed")
        prices.append({"label":item.label,"amount":item.amount})
    return {"currency":invoice.currency,"prices":prices,
            "total_amount":sum(p["amount"] for p in prices),"test":bool(invoice.test),
            "recurring":bool(invoice.recurring)}


async def read_invoice_form(client,entity,actor,req,check,authorize):
    route=await message_route(client,entity,actor,req,check,authorize,for_read=True)
    route.authorize(authorize)
    message=await client.get_messages(entity,ids=req.message_id)
    check()
    route.authorize(authorize)
    if (not isinstance(message,types.Message) or message.id!=req.message_id
            or not route.belongs(message)):
        raise TelyxError("native_invoice_message_identity_unconfirmed")
    media=invoice_media(message.media)
    base={"marked_id":route.peer.marked_id,**route.fields(),"message_id":req.message_id,
          "message_invoice":media,"payment_submitted":False}
    if "receipt_message_id" in media:
        return safe_form_result({**base,"form_available":False,"receipt_available":True,
                          "basis":"native_invoice_message_receipt_reference"})
    form=await client(functions.payments.GetPaymentFormRequest(
        types.InputInvoiceMessage(route.input_peer,req.message_id)))
    check()
    route.authorize(authorize)
    if (not isinstance(form,(types.payments.PaymentForm,types.payments.PaymentFormStars))
            or type(form.bot_id) is not int or form.bot_id<=0
            or not isinstance(form.title,str) or not isinstance(form.description,str)):
        raise TelyxError("native_payment_form_unconfirmed")
    authorize(form.bot_id)
    if (route.peer.kind=="bot" and not message.fwd_from and not message.via_bot_id and not message.out
            and form.bot_id!=route.peer.marked_id):
        raise TelyxError("native_payment_merchant_mismatch")
    projected={"title":form.title,"description":form.description,**form_invoice(form.invoice)}
    # A changed quote is evidence, not an automatic acceptance or rejection.
    # Do not expose form_id, provider URL, native_params, saved information,
    # saved credentials, private payment/transaction IDs, or raw TL objects.
    matching=all(projected[k]==media[k] for k in
                 ("title","description","currency","total_amount","test"))
    return safe_form_result({**base,"merchant_bot_id":form.bot_id,"form_invoice":projected,
                      "form_available":True,"message_form_matches":matching,
                      "receipt_available":False,"basis":"native_payment_form"})
