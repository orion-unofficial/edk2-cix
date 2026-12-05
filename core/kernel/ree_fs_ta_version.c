// SPDX-License-Identifier: BSD-2-Clause
/*
 * Copyright (c) 2017, 2019, Linaro Limited
 * Copyright (c) 2020, Arm Limited.
 */

#include <kernel/mutex.h>
#include <kernel/ree_fs_ta.h>
#include <signed_hdr.h>
#include <string.h>
#include <tee/tee_pobj.h>
#include <tee/tee_svc_storage.h>

struct ta_ver_db_hdr {
	uint32_t db_version;
	uint32_t nb_entries;
};

static const char ta_ver_db_obj_id[] = "ta_ver.db";
static struct mutex ta_ver_db_mutex = MUTEX_INITIALIZER;

TEE_Result ree_fs_check_update_ta_version(struct shdr_bootstrap_ta *hdr)
{
	struct shdr_bootstrap_ta hdr_entry = { };
	const struct tee_file_operations *ops = NULL;
	struct tee_file_handle *fh = NULL;
	TEE_Result res = TEE_SUCCESS;
	bool entry_found = false;
	size_t len = 0;
	unsigned int i = 0;
	struct ta_ver_db_hdr db_hdr = { };
	struct tee_pobj pobj = {
		.obj_id = (void *)ta_ver_db_obj_id,
		.obj_id_len = sizeof(ta_ver_db_obj_id)
	};

	ops = tee_svc_storage_file_ops(TEE_STORAGE_PRIVATE);
	if (!ops)
		return TEE_SUCCESS; /* Compiled with no secure storage */

	mutex_lock(&ta_ver_db_mutex);

	res = ops->open(&pobj, NULL, &fh);
	if (res != TEE_SUCCESS && res != TEE_ERROR_ITEM_NOT_FOUND)
		goto out;

	if (res == TEE_ERROR_ITEM_NOT_FOUND) {
		res = ops->create(&pobj, false, NULL, 0, NULL, 0, NULL, 0, &fh);
		if (res != TEE_SUCCESS)
			goto out;

		res = ops->write(fh, 0, &db_hdr, sizeof(db_hdr));
		if (res != TEE_SUCCESS)
			goto out;
	} else {
		len = sizeof(db_hdr);

		res = ops->read(fh, 0, &db_hdr, &len);
		if (res != TEE_SUCCESS) {
			goto out;
		} else if (len != sizeof(db_hdr)) {
			res = TEE_ERROR_BAD_STATE;
			goto out;
		}
	}

	for (i = 0; i < db_hdr.nb_entries; i++) {
		len = sizeof(hdr_entry);

		res = ops->read(fh, sizeof(db_hdr) + (i * len), &hdr_entry,
				&len);
		if (res != TEE_SUCCESS) {
			goto out;
		} else if (len != sizeof(hdr_entry)) {
			res = TEE_ERROR_BAD_STATE;
			goto out;
		}

		if (!memcmp(hdr->uuid, hdr_entry.uuid, sizeof(TEE_UUID))) {
			entry_found = true;
			break;
		}
	}

	if (entry_found) {
		if (hdr_entry.ta_version > hdr->ta_version) {
			res = TEE_ERROR_ACCESS_CONFLICT;
			goto out;
		} else if (hdr_entry.ta_version < hdr->ta_version) {
			len = sizeof(*hdr);
			res = ops->write(fh, sizeof(db_hdr) + (i * len), hdr,
					 len);
			if (res != TEE_SUCCESS)
				goto out;
		}
	} else {
		len = sizeof(*hdr);
		res = ops->write(fh, sizeof(db_hdr) + (db_hdr.nb_entries * len),
				 hdr, len);
		if (res != TEE_SUCCESS)
			goto out;

		db_hdr.nb_entries++;
		res = ops->write(fh, 0, &db_hdr, sizeof(db_hdr));
		if (res != TEE_SUCCESS)
			goto out;
	}

out:
	ops->close(&fh);
	mutex_unlock(&ta_ver_db_mutex);
	return res;
}
