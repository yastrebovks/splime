def describe_image(images: list, prompt: str = "Describe these images."):
    from splime_task import client

    return client.models.describe(images, prompt)
