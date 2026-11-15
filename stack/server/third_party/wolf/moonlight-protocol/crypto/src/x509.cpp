// Copied from Wolf (games-on-whales/wolf, MIT) src/moonlight-protocol/crypto/src/x509.cpp at dfbcda0;
// changes: Wolf's Sunshine-adapted client-cert verification (GPL-3) replaced by our own is_paired, DER equality only.

#include <crypto/crypto.hpp>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <openssl/pem.h>
#include <openssl/rsa.h>
#include <openssl/x509.h>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

namespace x509 {

pkey_ptr generate_key() {
  auto pkey = EVP_PKEY_new();
  if (!pkey) {
    throw std::runtime_error("Unable to create EVP_PKEY structure.");
  }

  EVP_PKEY_CTX *ctx = EVP_PKEY_CTX_new_id(EVP_PKEY_RSA, nullptr);
  if (!ctx) {
    throw std::runtime_error("Unable to generate 2048-bit RSA key.");
  }
  if (EVP_PKEY_keygen_init(ctx) <= 0) {
    throw std::runtime_error("Unable to generate 2048-bit RSA key.");
  }
  if (EVP_PKEY_CTX_set_rsa_keygen_bits(ctx, 2048) <= 0) {
    throw std::runtime_error("Unable to generate 2048-bit RSA key.");
  }
  if (EVP_PKEY_keygen(ctx, &pkey) <= 0) {
    throw std::runtime_error("Unable to generate 2048-bit RSA key.");
  }
  EVP_PKEY_CTX_free(ctx);

  return pkey_ptr(pkey, EVP_PKEY_free);
}

x509_ptr generate_x509(pkey_ptr pkey) {
  /* Allocate memory for the X509 structure. */
  X509 *x509 = X509_new();
  if (!x509) {
    throw std::runtime_error("Unable to create X509 structure.");
  }

  /* Set the serial number. */
  ASN1_INTEGER_set(X509_get_serialNumber(x509), 1); // Set the serial number.
  X509_set_version(x509, 2);

  auto valid_years = 630720000L; // This certificate is valid for 20 years
  X509_gmtime_adj(X509_get_notBefore(x509), 0);
  X509_gmtime_adj(X509_get_notAfter(x509), valid_years);

  /* Set the public key for our certificate. */
  X509_set_pubkey(x509, pkey.get());

  /* Build the subject name from scratch and use it for both subject and issuer
   * (self-signed). A fresh X509_NAME instead of editing the certificate's subject in
   * place: OpenSSL 4.0 returns a const name from X509_get_subject_name(). */
  X509_NAME *name = X509_NAME_new();

  /* Set the country code and common name. */
  X509_NAME_add_entry_by_txt(name, "C", MBSTRING_ASC, (unsigned char *)"IT", -1, -1, 0);
  X509_NAME_add_entry_by_txt(name, "O", MBSTRING_ASC, (unsigned char *)"GamesOnWhales", -1, -1, 0);
  X509_NAME_add_entry_by_txt(name, "CN", MBSTRING_ASC, (unsigned char *)"localhost", -1, -1, 0);
  X509_set_subject_name(x509, name);
  X509_set_issuer_name(x509, name);
  X509_NAME_free(name);

  /* Actually sign the certificate with our key. */
  if (!X509_sign(x509, pkey.get(), EVP_sha256())) {
    throw std::runtime_error("Error signing certificate.");
  }

  return x509_ptr(x509, X509_free);
}

x509_ptr cert_from_string(std::string_view cert) {
  BIO *bio;
  X509 *certificate;

  bio = BIO_new(BIO_s_mem());
  BIO_puts(bio, cert.data());
  certificate = PEM_read_bio_X509(bio, nullptr, nullptr, nullptr);

  BIO_free(bio);
  return x509_ptr(certificate, X509_free);
}

x509_ptr cert_from_file(std::string_view cert_path) {
  X509 *certificate;
  BIO *bio;

  bio = BIO_new(BIO_s_file());
  if (BIO_read_filename(bio, cert_path.data()) <= 0) {
    throw std::runtime_error("Error reading certificate");
  }
  certificate = PEM_read_bio_X509(bio, nullptr, nullptr, nullptr);

  BIO_free(bio);
  return x509_ptr(certificate, X509_free);
}

pkey_ptr pkey_from_file(std::string_view pkey_path) {
  EVP_PKEY *pkey;
  BIO *bio;

  bio = BIO_new(BIO_s_file());
  if (BIO_read_filename(bio, pkey_path.data()) <= 0) {
    throw std::runtime_error("Error reading private key");
  }
  pkey = PEM_read_bio_PrivateKey(bio, nullptr, nullptr, nullptr);

  BIO_free(bio);
  return pkey_ptr(pkey, EVP_PKEY_free);
}

bool write_to_disk(pkey_ptr pkey, std::string_view pkey_filename, x509_ptr x509, std::string_view cert_filename) {
  /* Open the PEM file for writing the key to disk. */
  FILE *pkey_file = fopen(pkey_filename.data(), "wb");
  if (!pkey_file) {
    throw std::runtime_error("Unable write file to disk.");
  }

  /* Write the key to disk. */
  bool ret = PEM_write_PrivateKey(pkey_file, pkey.get(), nullptr, nullptr, 0, nullptr, nullptr);
  fclose(pkey_file);

  if (!ret) {
    throw std::runtime_error("Unable to write file to disk.");
  }

  /* Open the PEM file for writing the certificate to disk. */
  FILE *x509_file = fopen(cert_filename.data(), "wb");
  if (!x509_file) {
    throw std::runtime_error("Unable to write file to disk.");
  }

  /* Write the certificate to disk. */
  ret = PEM_write_X509(x509_file, x509.get());
  fclose(x509_file);

  if (!ret) {
    throw std::runtime_error("Unable to write {} to disk.");
  }

  return true;
}

bool cert_exists(std::string_view pkey_filename, std::string_view cert_filename) {
  std::fstream pkey_fs(pkey_filename.data());
  std::fstream cert_fs(cert_filename.data());
  return pkey_fs.good() && cert_fs.good();
}

std::string get_cert_signature(x509_ptr cert) {
  const ASN1_BIT_STRING *asn1 = nullptr;
  X509_get0_signature(&asn1, nullptr, cert.get());

  /* ASN1_STRING accessors instead of reading the struct fields directly:
   * the ASN1 types are opaque in OpenSSL 4.0. */
  return {(const char *)ASN1_STRING_get0_data(asn1), (std::size_t)ASN1_STRING_length(asn1)};
}

std::string get_cert_pem(x509_ptr cert) {
  BIO *bio_out = BIO_new(BIO_s_mem());
  PEM_write_bio_X509(bio_out, cert.get());
  BUF_MEM *bio_buf;
  BIO_get_mem_ptr(bio_out, &bio_buf);
  std::string pem = std::string(bio_buf->data, bio_buf->length);
  BIO_free(bio_out);
  return pem;
}

std::string get_key_content(pkey_ptr pkey, bool private_key) {
  BIO *bio;

  bio = BIO_new(BIO_s_mem());

  if (private_key) {
    PEM_write_bio_PrivateKey(bio, pkey.get(), nullptr, nullptr, 0, nullptr, nullptr);
  } else {
    PEM_write_bio_PUBKEY(bio, pkey.get());
  }

  const int keylen = BIO_pending(bio);
  char *key = (char *)calloc(keylen + 1, 1);
  BIO_read(bio, key, keylen);
  BIO_free_all(bio);

  std::string result(key, static_cast<size_t>(keylen));
  free(key);
  return result;
}

std::string get_pkey_content(pkey_ptr pkey) {
  return get_key_content(std::move(pkey), true);
}

std::string get_cert_public_key(x509_ptr cert) {
  auto pkey = X509_get_pubkey(cert.get());
  if (!pkey) {
    return "";
  }
  return get_key_content(pkey_ptr(pkey, EVP_PKEY_free), false);
}

namespace {
/** @return the DER encoding of a certificate, empty if OpenSSL cannot produce it */
std::string to_der(X509 *cert) {
  if (!cert) {
    return {};
  }
  unsigned char *der = nullptr;
  const int len = i2d_X509(cert, &der);
  if (len <= 0) {
    return {};
  }
  std::string out(reinterpret_cast<const char *>(der), static_cast<size_t>(len));
  OPENSSL_free(der);
  return out;
}
} // namespace

bool is_paired(X509 *client, const std::vector<std::string> &paired_pems) {
  /* Our own client-certificate check, written from scratch. Wolf delegated this to
   * OpenSSL chain verification adapted from Sunshine (GPL-3), which also accepted
   * certs from an unknown issuer, whatever their key (a moonlight-embedded
   * workaround). Moonlight pairing is not a PKI: a client is paired exactly when
   * its certificate is one we stored at pairing time, so compare the DER
   * encodings. Nothing else is accepted. */
  const auto client_der = to_der(client);
  if (client_der.empty()) {
    return false;
  }

  for (const auto &pem : paired_pems) {
    if (to_der(cert_from_string(pem).get()) == client_der) {
      return true;
    }
  }
  return false;
}

} // namespace x509
