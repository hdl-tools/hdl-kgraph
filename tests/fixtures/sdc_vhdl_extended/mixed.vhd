-- With mixed.sv: basic names bind across languages in any case, extended ones
-- to the very same name only.
entity vent is port (ca : in bit); end entity;
entity \Vext\ is port (\Pp\ : in bit); end entity;
entity vtop is port (ca, cb : in bit); end entity;
architecture rtl of vtop is
begin
  basic : SVMOD port map (CA => ca, d => cb);
  same : \Ext\ port map (ca => ca, \P\ => cb);
  other : \EXT\ port map (ca => ca, \P\ => cb);
  unescaped : \SvMod\ port map (ca => ca);
  formal : SvMod port map (\D\ => ca);
end architecture;
