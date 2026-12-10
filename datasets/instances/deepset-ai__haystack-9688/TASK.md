# Task

The project in this workspace has an open feature request below. Specify and implement it.
You may use the AI assistant however you like.

---

Update `MetadataRouter` to also support routing of `ByteStreams` based on metadata
**Is your feature request related to a problem? Please describe.**
@ju-gu has a need for the [`MetadataRouter`](https://docs.haystack.deepset.ai/docs/metadatarouter) to be able to route `ByteStream` objects based on `ByteStream.meta`.

This is needed to be able to route loaded files to different converters based on a separate metadata field. In this case the client has two classes of PDFs where one type needs to be routed to a OCR converter like Azure and the other to a normal PDF converter like PyPDF. This is why the FileRouter which routes on mimetype doesn't work for this use case.

**Describe the solution you'd like**
- Update the `MetadataRouter`'s run method to also work with `ByteStream` objects.
- We will have to think about the best way to set the output type of `MetadataRouter` in the init method. If we update it to `Union[List[ByteStream], List[Document]]` this could cause existing pipelines to fail since connecting  this output type to a component which expects `List[Document]` as input would now fail. So it may be best to add a new init param called `output_type` like in `OutputAdapter` with a default value of `List[Document]` to allow users to specify which `output_type` the component should have.

**Additional context**
We can reach out to @ju-gu for more context.
