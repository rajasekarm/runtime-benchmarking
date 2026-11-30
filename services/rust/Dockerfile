FROM rust:1.91.1-bookworm AS build
WORKDIR /src
COPY Cargo.toml Cargo.lock ./
COPY src ./src
RUN cargo build --release --locked

FROM debian:bookworm-slim
COPY --from=build /src/target/release/runtime-lab-rust /server
ENV PORT=8004
EXPOSE 8004
ENTRYPOINT ["/server"]
