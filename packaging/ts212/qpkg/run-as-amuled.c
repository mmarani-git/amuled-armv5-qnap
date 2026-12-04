#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <grp.h>
#include <pwd.h>
#include <shadow.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

static const char account[] = "amuled-svc";
static const char identity_path[] = "/mnt/HDA_ROOT/.config/aMuleTS212/identity";

static int fail(const char *message)
{
	fprintf(stderr, "run-as-amuled: %s\n", message);
	return 1;
}

int main(int argc, char **argv)
{
	struct passwd *pw;
	struct spwd *shadow;
	struct group *group;
	struct stat identity_stat;
	FILE *identity;
	unsigned int uid, gid;
	char trailing;
	int fd;
	uid_t ruid, euid, suid;
	gid_t rgid, egid, sgid;
	int matches = 0;

	if (argc < 2)
		return fail("expected a command");
	if (geteuid() != 0)
		return fail("must be started by root");

	fd = open(identity_path, O_RDONLY | O_NOFOLLOW);
	if (fd < 0)
		return fail("cannot open protected service identity");
	if (fstat(fd, &identity_stat) != 0 || !S_ISREG(identity_stat.st_mode) ||
	    identity_stat.st_uid != 0 || (identity_stat.st_mode & 077) != 0) {
		close(fd);
		return fail("service identity file is not protected");
	}
	identity = fdopen(fd, "r");
	if (!identity) {
		close(fd);
		return fail("cannot read service identity");
	}
	if (fscanf(identity, "%u %u %c", &uid, &gid, &trailing) != 2 ||
	    uid == 0 || uid >= 65534 || gid == 0 || gid >= 65534) {
		fclose(identity);
		return fail("invalid service identity");
	}
	fclose(identity);

	pw = getpwnam(account);
	if (!pw || pw->pw_uid != uid || pw->pw_gid != gid ||
	    strcmp(pw->pw_shell, "/bin/false") != 0)
		return fail("service account is missing or has unexpected properties");
	shadow = getspnam(account);
	if (!shadow || !shadow->sp_pwdp ||
	    (shadow->sp_pwdp[0] != '!' && shadow->sp_pwdp[0] != '*'))
		return fail("service account password is not locked");

	setpwent();
	while ((pw = getpwent()) != NULL) {
		if (pw->pw_uid == uid)
			matches++;
	}
	endpwent();
	if (matches != 1)
		return fail("service UID is not unique");

	group = getgrnam(account);
	if (!group || group->gr_gid != gid)
		return fail("service group is missing or has unexpected properties");
	matches = 0;
	setgrent();
	while ((group = getgrent()) != NULL) {
		if (group->gr_gid == gid)
			matches++;
	}
	endgrent();
	if (matches != 1)
		return fail("service GID is not unique");

	if (setgroups(0, NULL) != 0 || setresgid(gid, gid, gid) != 0 ||
	    setresuid(uid, uid, uid) != 0) {
		perror("run-as-amuled: dropping privileges");
		return 1;
	}
	if (getresuid(&ruid, &euid, &suid) != 0 ||
	    getresgid(&rgid, &egid, &sgid) != 0 ||
	    ruid != uid || euid != uid || suid != uid ||
	    rgid != gid || egid != gid || sgid != gid ||
	    getgroups(0, NULL) != 0)
		return fail("privilege drop verification failed");
	errno = 0;
	if (setuid(0) == 0 || errno != EPERM)
		return fail("root privileges could be regained");

	execvp(argv[1], &argv[1]);
	perror("run-as-amuled: exec");
	return 1;
}
