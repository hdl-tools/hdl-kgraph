-- #412: two copies of a VHDL leaf under top, u1 in its own scope and u2 in a
-- generate block, and a loop g of them.
library ieee; use ieee.std_logic_1164.all;
entity vleaf is port (ca, cb, d : in std_logic; q : out std_logic); end entity;
architecture rtl of vleaf is
  signal a_q : std_logic;
begin
  p1 : process (ca) begin if rising_edge(ca) then a_q <= d; end if; end process;
  p2 : process (cb) begin if rising_edge(cb) then q <= a_q; end if; end process;
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity top is port (ca, cb : in std_logic; d : in std_logic_vector(3 downto 0);
  q : out std_logic_vector(3 downto 0)); end entity;
architecture rtl of top is
begin
  u1 : entity work.vleaf port map (ca => ca, cb => cb, d => d(0), q => q(0));
  b : if true generate
    u2 : entity work.vleaf port map (ca => ca, cb => cb, d => d(1), q => q(1));
  end generate;
  g : for i in 2 to 3 generate
    u3 : entity work.vleaf port map (ca => ca, cb => cb, d => d(i), q => q(i));
  end generate;
end architecture;
