"""Base Page Object encapsulating Flask test client requests and assertions."""


class BasePage:
    def __init__(self, client):
        self.client = client

    def get(self, path, follow_redirects=False):
        return self.client.get(path, follow_redirects=follow_redirects)

    def post(self, path, data=None, follow_redirects=False, headers=None):
        return self.client.post(path, data=data or {}, follow_redirects=follow_redirects, headers=headers or {})

    def post_json(self, path, payload=None):
        return self.client.post(
            path,
            json=payload or {},
            headers={"X-Requested-With": "XMLHttpRequest"},
        )

    def delete(self, path):
        return self.client.delete(path, headers={"X-Requested-With": "XMLHttpRequest"})

    @staticmethod
    def html(response):
        return response.get_data(as_text=True)
