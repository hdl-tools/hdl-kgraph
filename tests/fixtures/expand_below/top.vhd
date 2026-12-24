-- top.sv in VHDL (#662).
library ieee;
use ieee.std_logic_1164.all;
entity leaf is port (ca, cb, d : in std_logic); end leaf;
architecture rtl of leaf is
  signal r, s : std_logic;
begin
  process (ca) begin if rising_edge(ca) then r <= d; end if; end process;
  process (cb) begin if rising_edge(cb) then s <= r; end if; end process;
end rtl;

library ieee;
use ieee.std_logic_1164.all;
entity wrap is port (ca, cb, d : in std_logic); end wrap;
architecture rtl of wrap is
begin
  w : entity work.leaf port map (ca => ca, cb => cb, d => d);
end rtl;

library ieee;
use ieee.std_logic_1164.all;
entity mid is port (ca, cb, d : in std_logic); end mid;
architecture rtl of mid is
begin
  h : entity work.wrap port map (ca => ca, cb => cb, d => d);
end rtl;

library ieee;
use ieee.std_logic_1164.all;
entity top is port (ca, cb, d : in std_logic); end top;
architecture rtl of top is
begin
  p : entity work.mid port map (ca => ca, cb => cb, d => d);
  p2 : entity work.mid port map (ca => ca, cb => cb, d => d);
  u : entity work.wrap port map (ca => ca, cb => cb, d => d);
end rtl;
