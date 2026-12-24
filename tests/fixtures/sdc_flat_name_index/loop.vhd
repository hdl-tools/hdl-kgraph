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
entity mid is
  port (ca, cb : in std_logic; d : in std_logic_vector(12 downto 0);
        q : out std_logic_vector(12 downto 0));
end entity;
architecture rtl of mid is
begin
  g : for i in 0 to 12 generate
    u : entity work.leaf port map (ca => ca, cb => cb, d => d(i), q => q(i));
  end generate;
end architecture;
library ieee;
use ieee.std_logic_1164.all;
entity top is
  port (ca, cb : in std_logic; d : in std_logic_vector(12 downto 0);
        q : out std_logic_vector(12 downto 0));
end entity;
architecture rtl of top is
begin
  m : entity work.mid port map (ca => ca, cb => cb, d => d, q => q);
end architecture;
