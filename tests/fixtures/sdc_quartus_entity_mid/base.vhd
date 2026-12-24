-- #513: an instance p of the entity leaf, and an instance leaf holding a p.
library ieee; use ieee.std_logic_1164.all;
entity leaf is port (ca, cb, d : in std_logic; q : out std_logic); end entity;
architecture leaf_rtl of leaf is
  signal a_q : std_logic;
begin
  process (ca) begin if rising_edge(ca) then a_q <= d; end if; end process;
  process (cb) begin if rising_edge(cb) then q <= a_q; end if; end process;
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity other is port (ca, cb, d : in std_logic; q : out std_logic); end entity;
architecture other_rtl of other is
  signal a_q : std_logic;
begin
  process (ca) begin if rising_edge(ca) then a_q <= d; end if; end process;
  process (cb) begin if rising_edge(cb) then q <= a_q; end if; end process;
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity wrap is port (ca, cb, d : in std_logic; q : out std_logic); end entity;
architecture rtl of wrap is
begin
  p : entity work.other port map (ca => ca, cb => cb, d => d, q => q);
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity top is port (ca, cb, d, e : in std_logic; q, r : out std_logic); end entity;
architecture rtl of top is
begin
  p : entity work.leaf port map (ca => ca, cb => cb, d => d, q => q);
  leaf : entity work.wrap port map (ca => ca, cb => cb, d => e, q => r);
end architecture;
