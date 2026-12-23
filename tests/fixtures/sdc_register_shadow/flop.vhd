-- #415: the VHDL twin of flop.sv.
library ieee; use ieee.std_logic_1164.all;
entity leaf is port (ca, cb, d : in std_logic; q : out std_logic); end entity;
architecture rtl of leaf is
  signal a_q : std_logic;
begin
  p1 : process (ca) begin if rising_edge(ca) then a_q <= d; end if; end process;
  p2 : process (cb) begin if rising_edge(cb) then q <= a_q; end if; end process;
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity top is port (ca, cb, d, e : in std_logic; q, r : out std_logic); end entity;
architecture rtl of top is
  signal a, s : std_logic;
begin
  p1 : process (ca) begin if rising_edge(ca) then a <= d; end if; end process;
  p2 : process (cb) begin if rising_edge(cb) then s <= a; end if; end process;
  r <= s;
  g : if true generate
    s_reg : entity work.leaf port map (ca => ca, cb => cb, d => e, q => q);
  end generate;
end architecture;
