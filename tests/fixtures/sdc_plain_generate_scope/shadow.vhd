-- #401: plain.sv in VHDL (#352): an instance u beside an instance u
-- inside the if-generate g. A plain path u/... names the first alone.
library ieee;
use ieee.std_logic_1164.all;
entity leaf is
  port (ca, cb, d : in std_logic; q : out std_logic);
end entity;
architecture rtl of leaf is
  signal a_q : std_logic;
begin
  process (ca) begin if rising_edge(ca) then a_q <= d; end if; end process;
  process (cb) begin if rising_edge(cb) then q <= a_q; end if; end process;
end architecture;
library ieee;
use ieee.std_logic_1164.all;
entity top is
  port (ca, cb, cc, cd : in std_logic; d : in std_logic_vector(1 downto 0); q : out std_logic_vector(1 downto 0));
end entity;
architecture rtl of top is
begin
  u : entity work.leaf port map (ca => ca, cb => cb, d => d(0), q => q(0));
  g : if true generate
    u : entity work.leaf port map (ca => ca, cb => cb, d => d(1), q => q(1));
  end generate;
end architecture;
