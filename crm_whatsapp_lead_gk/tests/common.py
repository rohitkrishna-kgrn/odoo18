import copy

# The payload from the specification (Meta's own sample).
SAMPLE = {
    "object": "whatsapp_business_account",
    "entry": [{
        "id": "0",
        "time": 1798022994,
        "changes": [{
            "field": "messages",
            "value": {
                "messaging_product": "whatsapp",
                "metadata": {"display_phone_number": "16505551111",
                             "phone_number_id": "123456123"},
                "contacts": [{"profile": {"name": "test user name"},
                              "wa_id": "16315551181",
                              "user_id": "US.13491208655302741918"}],
                "messages": [{"id": "ABGGFlA5Fpa", "timestamp": "1504902988",
                              "from": "16315551181",
                              "from_user_id": "US.13491208655302741918",
                              "type": "text",
                              "text": {"body": "this is a text message"}}],
            },
        }],
    }],
}


def payload(message=None, contact=None, **value):
    """The sample, with parts of its message / contact / value replaced."""
    data = copy.deepcopy(SAMPLE)
    target = data['entry'][0]['changes'][0]['value']
    target['messages'][0].update(message or {})
    target['contacts'][0].update(contact or {})
    target.update(value)
    return data
