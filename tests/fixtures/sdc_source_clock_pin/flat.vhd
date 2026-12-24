library ieee;
use ieee.std_logic_1164.all;
entity leaf is
  port (ck, d : in std_logic; q : out std_logic);
end entity;
architecture rtl of leaf is
  signal div, r : std_logic;
begin
  process (ck) begin if rising_edge(ck) then div <= not div; end if; end process;
  process (div) begin if rising_edge(div) then r <= d; end if; end process;
  process (ck) begin if rising_edge(ck) then q <= r; end if; end process;
end architecture;
library ieee;
use ieee.std_logic_1164.all;
entity top is
  port (ca, cb, d, e : in std_logic; q, s : out std_logic);
end entity;
architecture rtl of top is
begin
  p : entity work.leaf port map (ck => ca, d => d, q => q);
  v : entity work.leaf port map (ck => cb, d => e, q => s);
end architecture;
