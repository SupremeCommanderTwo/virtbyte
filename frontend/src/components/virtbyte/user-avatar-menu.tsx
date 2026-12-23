"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import { ChevronDown, Globe, Loader2, LogOut, ShieldCheck, UserCog, Users } from "lucide-react";
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Separator } from "@/components/ui/separator";
import { Textarea } from "@/components/ui/textarea";
import { useToast } from "@/hooks/use-toast";
import { LOCALE_META, SUPPORTED_LOCALES, isSupportedLocale, type Locale } from "@/lib/i18n";
import { useProfile, useSignOut, useUpdateProfile } from "@/queries/session";
import { Field } from "./form-bits";
import { useI18n } from "./i18n-provider";
import type { SectionId, Viewer } from "./types";

const TIMEZONES = [
  "UTC",
  "America/New_York",
  "America/Los_Angeles",
  "Europe/London",
  "Europe/Berlin",
  "Asia/Novosibirsk",
  "Asia/Tokyo",
] as const;

export function initialsFor(name: string): string {
  const words = name.trim().split(/\s+/).filter(Boolean);
  return (
    words
      .slice(0, 2)
      .map((word) => word[0]?.toUpperCase() ?? "")
      .join("") || "U"
  );
}

export function UserAvatarMenu({
  viewer,
  onNavigate,
}: {
  viewer: Viewer;
  onNavigate: (section: SectionId) => void;
}) {
  const { t } = useI18n();
  const signOut = useSignOut();
  const [menuOpen, setMenuOpen] = React.useState(false);
  const [editOpen, setEditOpen] = React.useState(false);
  const profileQuery = useProfile({ enabled: menuOpen || editOpen });
  const profile = profileQuery.data;

  const displayName = profile?.display_name ?? viewer.name;
  const avatarUrl = profile?.avatar_url ?? viewer.avatarUrl;
  const email = profile?.email ?? viewer.email;
  const username = profile?.username ?? viewer.username;

  return (
    <>
      <Popover open={menuOpen} onOpenChange={setMenuOpen}>
        <PopoverTrigger asChild>
          <button
            type="button"
            aria-label={t("profile.openMenu")}
            className="flex items-center gap-2 rounded-full border bg-background/80 p-0.5 pr-2 text-left transition-colors hover:bg-accent focus-visible:outline-2 focus-visible:outline-ring"
          >
            <Avatar className="size-7">
              {avatarUrl ? <AvatarImage src={avatarUrl} alt={displayName} /> : null}
              <AvatarFallback className="bg-primary/10 text-[11px] font-semibold text-primary">
                {initialsFor(displayName)}
              </AvatarFallback>
            </Avatar>
            <span className="hidden max-w-28 truncate text-xs font-medium text-foreground sm:inline">
              {displayName}
            </span>
            <ChevronDown className="size-3.5 text-muted-foreground" aria-hidden="true" />
          </button>
        </PopoverTrigger>

        <PopoverContent align="start" sideOffset={8} className="w-72 p-0">
          <div className="flex items-start gap-3 p-4">
            <Avatar className="size-10 border">
              {avatarUrl ? <AvatarImage src={avatarUrl} alt={displayName} /> : null}
              <AvatarFallback className="bg-primary/10 text-xs font-semibold text-primary">
                {initialsFor(displayName)}
              </AvatarFallback>
            </Avatar>
            <div className="min-w-0 flex-1 space-y-1">
              <p className="truncate text-sm font-semibold text-foreground">{displayName}</p>
              <p className="truncate text-xs text-muted-foreground">
                {email ?? (username ? `@${username}` : viewer.mode === "oidc" ? t("profile.oidcSession") : t("profile.localOperator"))}
              </p>
              <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
                <Badge variant={viewer.admin ? "default" : "secondary"} className="text-[10px]">
                  <ShieldCheck className="mr-1 size-3" aria-hidden="true" />
                  {viewer.admin
                    ? t("header.platformAdmin")
                    : viewer.projectRoles[0]?.role_name ?? t("header.projectMember")}
                </Badge>
                {profile?.timezone ? (
                  <span className="inline-flex items-center gap-1 text-[11px] text-muted-foreground">
                    <Globe className="size-3" aria-hidden="true" />
                    {profile.timezone}
                  </span>
                ) : null}
              </div>
            </div>
          </div>

          {profile?.job_title ? (
            <div className="border-t bg-muted/20 px-4 py-2 text-xs text-muted-foreground">
              {profile.job_title}
            </div>
          ) : null}

          <Separator />

          <div className="space-y-1 p-1.5">
            {viewer.userId ? (
              <Button
                variant="ghost"
                size="sm"
                className="w-full justify-start gap-2 font-normal"
                onClick={() => {
                  setMenuOpen(false);
                  setEditOpen(true);
                }}
              >
                <UserCog className="size-4 text-muted-foreground" aria-hidden="true" />
                {t("profile.editProfile")}
              </Button>
            ) : null}

            {viewer.admin ? (
              <Button
                variant="ghost"
                size="sm"
                className="w-full justify-start gap-2 font-normal"
                onClick={() => {
                  setMenuOpen(false);
                  onNavigate("users");
                }}
              >
                <Users className="size-4 text-muted-foreground" aria-hidden="true" />
                {t("profile.manageUsers")}
              </Button>
            ) : null}

            {viewer.canSignOut ? (
              <Button
                variant="ghost"
                size="sm"
                disabled={signOut.isPending}
                className="w-full justify-start gap-2 font-normal text-destructive hover:text-destructive"
                onClick={() => {
                  setMenuOpen(false);
                  signOut.mutate();
                }}
              >
                <LogOut className="size-4" aria-hidden="true" />
                {signOut.isPending ? t("profile.signingOut") : t("profile.signOut")}
              </Button>
            ) : null}
          </div>
        </PopoverContent>
      </Popover>

      <ProfileEditDialog open={editOpen} onOpenChange={setEditOpen} />
    </>
  );
}

function ProfileEditDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const { t } = useI18n();
  const profileQuery = useProfile({ enabled: open });
  const profile = profileQuery.data;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-xl">
        <DialogHeader>
          <DialogTitle>{t("profile.editProfileTitle")}</DialogTitle>
          <DialogDescription>{t("profile.editProfileDescription")}</DialogDescription>
        </DialogHeader>

        {profileQuery.isLoading || !profile ? (
          <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground">
            <Loader2 className="size-4 animate-spin" aria-hidden="true" />
            {t("common.loading")}
          </div>
        ) : (
          <ProfileEditForm
            key={`${profile.id ?? "self"}-${open ? "open" : "closed"}`}
            profile={profile}
            onClose={() => onOpenChange(false)}
          />
        )}
      </DialogContent>
    </Dialog>
  );
}

const AUTO_LOCALE_OPTION = "__auto__";

function ProfileEditForm({
  profile,
  onClose,
}: {
  profile: NonNullable<ReturnType<typeof useProfile>["data"]>;
  onClose: () => void;
}) {
  const { t, setLocale } = useI18n();
  const { toast } = useToast();
  const updateProfile = useUpdateProfile();

  const [displayName, setDisplayName] = React.useState(profile.display_name);
  const [fullName, setFullName] = React.useState(profile.full_name ?? "");
  const [email, setEmail] = React.useState(profile.email ?? "");
  const [jobTitle, setJobTitle] = React.useState(profile.job_title ?? "");
  const [avatarUrl, setAvatarUrl] = React.useState(profile.avatar_url ?? "");
  const [timezone, setTimezone] = React.useState(profile.timezone || "UTC");
  const [selectedLocale, setSelectedLocale] = React.useState<string>(
    isSupportedLocale(profile.locale) ? profile.locale : AUTO_LOCALE_OPTION
  );
  const [bio, setBio] = React.useState(profile.bio ?? "");
  const [currentPassword, setCurrentPassword] = React.useState("");
  const [newPassword, setNewPassword] = React.useState("");
  const [confirmPassword, setConfirmPassword] = React.useState("");

  const passwordMismatch = Boolean(newPassword && newPassword !== confirmPassword);

  return (
    <form
      className="space-y-5 pt-2"
      onSubmit={(e) => {
        e.preventDefault();
        if (!displayName.trim() || passwordMismatch) return;
        const nextLocale: Locale | null =
          selectedLocale === AUTO_LOCALE_OPTION || !isSupportedLocale(selectedLocale)
            ? null
            : selectedLocale;
        updateProfile.mutate(
          {
            display_name: displayName.trim(),
            full_name: fullName.trim() || null,
            email: email.trim() || null,
            job_title: jobTitle.trim() || null,
            avatar_url: avatarUrl.trim() || null,
            bio: bio.trim() || null,
            timezone: timezone || "UTC",
            locale: nextLocale,
            current_password: newPassword ? currentPassword : null,
            new_password: newPassword || null,
          },
          {
            onSuccess: () => {
              setLocale(nextLocale);
              toast({ title: t("profile.updatedTitle"), description: displayName.trim() });
              onClose();
            },
            onError: (err) =>
              toast({
                variant: "destructive",
                title: t("profile.saveErrorTitle"),
                description: err instanceof Error ? err.message : t("profile.updateFailed"),
              }),
          }
        );
      }}
    >
      <div className="flex items-center gap-4 rounded-lg border bg-muted/20 p-3.5">
        <Avatar className="size-12 border">
          {avatarUrl.trim() ? <AvatarImage src={avatarUrl.trim()} alt={displayName} /> : null}
          <AvatarFallback className="bg-primary/10 text-sm font-semibold text-primary">
            {initialsFor(displayName || profile.display_name)}
          </AvatarFallback>
        </Avatar>
        <div className="min-w-0 flex-1 space-y-0.5">
          <p className="text-sm font-medium">{displayName || profile.display_name}</p>
          <p className="font-mono text-xs text-muted-foreground">
            @{profile.username ?? t("coreUi.profile.accountFallback")} ·{" "}
            {profile.platform_admin
              ? t("header.platformAdmin")
              : profile.project_roles[0]?.role_name ?? t("header.projectMember")}
          </p>
        </div>
      </div>

      <div className="grid gap-4 sm:grid-cols-2">
        <Field label={t("profile.displayName")} htmlFor="prof-display" required>
          <Input
            id="prof-display"
            value={displayName}
            onChange={(e) => setDisplayName(e.target.value)}
          />
        </Field>
        <Field label={t("profile.fullName")} htmlFor="prof-full">
          <Input id="prof-full" value={fullName} onChange={(e) => setFullName(e.target.value)} />
        </Field>
        <Field label={t("profile.email")} htmlFor="prof-email">
          <Input id="prof-email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} />
        </Field>
        <Field label={t("profile.jobTitle")} htmlFor="prof-job">
          <Input
            id="prof-job"
            value={jobTitle}
            onChange={(e) => setJobTitle(e.target.value)}
            placeholder={t("profile.jobTitlePlaceholder")}
          />
        </Field>
        <Field label={t("profile.avatarUrl")} htmlFor="prof-avatar">
          <Input
            id="prof-avatar"
            value={avatarUrl}
            onChange={(e) => setAvatarUrl(e.target.value)}
            placeholder="https://..."
          />
        </Field>
        <Field label={t("profile.timezone")}>
          <ResourceSelect
            value={timezone}
            onValueChange={setTimezone}
            title={t("profile.timezone")}
            options={TIMEZONES.map((tz) => ({ value: tz, label: tz }))}
          />
        </Field>
        <Field label={t("profile.language")}>
          <Select value={selectedLocale} onValueChange={setSelectedLocale}>
            <SelectTrigger>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={AUTO_LOCALE_OPTION}>{t("header.autoLanguage")}</SelectItem>
              {SUPPORTED_LOCALES.map((code) => (
                <SelectItem key={code} value={code}>
                  {LOCALE_META[code].nativeName} ({LOCALE_META[code].code})
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Field>
      </div>

      <Field label={t("profile.bio")} htmlFor="prof-bio">
        <Textarea id="prof-bio" rows={3} value={bio} onChange={(e) => setBio(e.target.value)} />
      </Field>

      <div className="space-y-3 rounded-lg border p-4">
        <p className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
          {t("profile.changePassword")}
        </p>
        <div className="grid gap-3 sm:grid-cols-3">
          <Field label={t("profile.currentPassword")} htmlFor="prof-cur-pw">
            <Input
              id="prof-cur-pw"
              type="password"
              value={currentPassword}
              onChange={(e) => setCurrentPassword(e.target.value)}
            />
          </Field>
          <Field label={t("profile.newPassword")} htmlFor="prof-new-pw">
            <Input
              id="prof-new-pw"
              type="password"
              minLength={4}
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
            />
          </Field>
          <Field label={t("profile.confirmPassword")} htmlFor="prof-conf-pw">
            <Input
              id="prof-conf-pw"
              type="password"
              value={confirmPassword}
              onChange={(e) => setConfirmPassword(e.target.value)}
            />
          </Field>
        </div>
        {passwordMismatch ? (
          <p className="text-xs text-destructive">{t("profile.passwordMismatch")}</p>
        ) : null}
      </div>

      <DialogFooter>
        <Button type="button" variant="outline" onClick={onClose}>
          {t("common.cancel")}
        </Button>
        <Button
          type="submit"
          disabled={!displayName.trim() || passwordMismatch || updateProfile.isPending}
        >
          {updateProfile.isPending ? t("common.saving") : t("common.saveChanges")}
        </Button>
      </DialogFooter>
    </form>
  );
}
