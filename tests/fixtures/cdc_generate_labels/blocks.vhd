-- #393: design A in VHDL (#352): two if-generates g1 and g2 hold an
-- instance u each, beside v.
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
  port (ca, cb : in std_logic; d : in std_logic_vector(2 downto 0); q : out std_logic_vector(2 downto 0));
end entity;
architecture rtl of top is
begin
  g1 : if true generate
    u : entity work.leaf port map (ca => ca, cb => cb, d => d(0), q => q(0));
  end generate;
  g2 : if true generate
    u : entity work.leaf port map (ca => ca, cb => cb, d => d(1), q => q(1));
  end generate;
  v : entity work.leaf port map (ca => ca, cb => cb, d => d(2), q => q(2));
end architecture;
