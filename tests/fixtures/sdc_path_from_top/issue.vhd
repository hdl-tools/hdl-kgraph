-- #647: issue.sv in VHDL.
library ieee; use ieee.std_logic_1164.all;
entity leaf is port (ca, cb, d : in std_logic; q : out std_logic); end leaf;
architecture rtl of leaf is
  signal R : std_logic;
begin
  process (ca) begin if rising_edge(ca) then R <= d; end if; end process;
  process (cb) begin if rising_edge(cb) then q <= R; end if; end process;
end rtl;
library ieee; use ieee.std_logic_1164.all;
entity mid is port (ca, cb, d : in std_logic; q : out std_logic); end mid;
architecture rtl of mid is
begin
  P : entity work.leaf port map (ca => ca, cb => cb, d => d, q => q);
end rtl;
library ieee; use ieee.std_logic_1164.all;
entity top is port (ca, cb, d, e : in std_logic; q1, q2 : out std_logic); end top;
architecture rtl of top is
begin
  X : entity work.mid port map (ca => ca, cb => cb, d => d, q => q1);
  Y : entity work.mid port map (ca => ca, cb => cb, d => e, q => q2);
end rtl;
