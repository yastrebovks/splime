FROM scratch
# rootfs is a future trusted, closed Ubuntu/glibc+Python+SDK dependency tree.
# Its manifest/digest must be produced and verified BEFORE this build.
COPY rootfs/ /
USER 65532:65532
WORKDIR /output
ENTRYPOINT ["/opt/splime/python/bin/python3.13", "-I", "-B", "-m", "spl.personal.qualification_guest12"]
