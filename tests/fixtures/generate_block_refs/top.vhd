-- As top.sv: signals of one name in the architecture and in its blocks (#476).
library ieee;
use ieee.std_logic_1164.all;
entity leaf is
  port (ck, d : in std_logic; q : out std_logic);
end entity;
architecture rtl of leaf is
begin
  process (ck) begin if rising_edge(ck) then q <= d; end if; end process;
end architecture;

library ieee;
use ieee.std_logic_1164.all;
entity top is
  port (ca, cb, d, e : in std_logic; q : out std_logic_vector(5 downto 0));
end entity;
architecture str of top is
  signal a_q : std_logic;
begin
  process (ca) begin if rising_edge(ca) then a_q <= d; end if; end process;
  process (ca) begin if rising_edge(ca) then q(0) <= a_q; end if; end process;

  own : if true generate                            -- a_q -> cb
    signal a_q : std_logic;
  begin
    process (ca) begin if rising_edge(ca) then a_q <= e; end if; end process;
    process (cb) begin if rising_edge(cb) then q(1) <= a_q; end if; end process;
  end generate;
  prt : block                                       -- d -> cb
    signal d : std_logic;
  begin
    process (ca) begin if rising_edge(ca) then d <= e; end if; end process;
    process (cb) begin if rising_edge(cb) then q(2) <= d; end if; end process;
  end block;
  lp : for i in 0 to 1 generate
    signal a_q : std_logic_vector(1 downto 0);
  begin
    process (cb) begin if rising_edge(cb) then a_q(0) <= e; end if; end process;
    deep : if true generate                         -- a_q of the loop -> ca
      u : entity work.leaf port map (ck => ca, d => a_q(0), q => q(3));
    end generate;
  end generate;
end architecture;
